"""nim_swarm.agents."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .common import REQUEST_TIMESTAMPS, RPM_LOCK


ACTIVE: dict[str, int] = {}
ACTIVE_LOCK = threading.Lock()
STOPPING = threading.Event()


def _killpg(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def run_agent(key: str, cmd: list[str], *, cwd: Path, stdout: Any, stderr: Any, timeout: float, env: dict[str, str]) -> int:
    """Run an agent in its own process group so a stop/timeout can kill everything it spawned.

    Returns the exit code, 124 on timeout, 143 when the run is being stopped.
    """
    if STOPPING.is_set():
        return 143
    proc = subprocess.Popen(cmd, cwd=str(cwd), stdout=stdout, stderr=stderr, env=env, start_new_session=True)
    with ACTIVE_LOCK:
        ACTIVE[key] = proc.pid
    try:
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            return 124
    finally:
        with ACTIVE_LOCK:
            ACTIVE.pop(key, None)


def kill_all(sig: int = signal.SIGTERM, grace: float = 5.0) -> list[str]:
    """Signal every active agent process group; SIGKILL whatever is still alive after `grace` seconds."""
    STOPPING.set()
    with ACTIVE_LOCK:
        victims = dict(ACTIVE)
    for pid in victims.values():
        _killpg(pid, sig)
    deadline = time.monotonic() + grace
    for pid in victims.values():
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)
            except (ProcessLookupError, PermissionError):
                break
            time.sleep(0.05)
        else:
            _killpg(pid, signal.SIGKILL)
    return sorted(victims)


def throttle_direct_calls(max_rpm: int = 30) -> None:
    with RPM_LOCK:
        now = time.monotonic()
        REQUEST_TIMESTAMPS[:] = [t for t in REQUEST_TIMESTAMPS if now - t < 60.0]
        if len(REQUEST_TIMESTAMPS) >= max_rpm:
            sleep_for = max(0.5, 60.0 - (now - REQUEST_TIMESTAMPS[0]) + 0.2)
            time.sleep(sleep_for)
            now = time.monotonic()
            REQUEST_TIMESTAMPS[:] = [t for t in REQUEST_TIMESTAMPS if now - t < 60.0]
        REQUEST_TIMESTAMPS.append(time.monotonic())


def parse_opencode_jsonl(jsonl_path: Path) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "tool_calls": 0,
        "tool_errors": 0,
        "api_errors": 0,
        "steps": 0,
        "last_error": None,
        "session_id": None,
        "events": [],
    }
    if not jsonl_path.exists():
        return stats
    for line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("sessionID") and not stats["session_id"]:
            stats["session_id"] = ev["sessionID"]
        etype = ev.get("type")
        part = ev.get("part") or {}
        if etype == "step_finish":
            stats["steps"] += 1
            toks = part.get("tokens") or {}
            stats["input_tokens"] += int(toks.get("input") or 0)
            stats["output_tokens"] += int(toks.get("output") or 0)
            stats["reasoning_tokens"] += int(toks.get("reasoning") or 0)
            stats["events"].append(
                f"step_finish ({part.get('reason','done')}) in={toks.get('input',0)} out={toks.get('output',0)}"
            )
        elif etype == "tool_use":
            stats["tool_calls"] += 1
            tool_name = part.get("tool") or "tool"
            state = part.get("state") or {}
            inp = state.get("input") or {}
            detail = inp.get("path") or inp.get("command") or inp.get("pattern") or ""
            if isinstance(detail, str) and len(detail) > 90:
                detail = detail[:87] + "..."
            meta = (state.get("metadata") or {}).get("metadata") or {}
            is_err = state.get("status") == "error" or (
                isinstance(meta.get("exit"), int) and meta.get("exit") != 0
            )
            if is_err:
                stats["tool_errors"] += 1
            stats["events"].append(f"[{'ERR' if is_err else 'TOOL'}] {tool_name}: {detail}")
        elif etype == "text":
            txt = (part.get("text") or "").strip().splitlines()
            if txt:
                stats["events"].append(f"[TEXT] {txt[0][:100]}")
        elif etype == "error":
            stats["api_errors"] += 1
            err = ev.get("error") or {}
            msg = err.get("message") or str(err)[:160]
            stats["last_error"] = msg
            stats["events"].append(f"[ERROR] {msg[:120]}")
    stats["events"] = stats["events"][-14:]
    return stats


def opencode_run_cmd(model_alias: str, title: str, prompt: str) -> list[str]:
    cmd = ["opencode", "run", "--auto", "--title", title, "--model", f"nim-proxy/{model_alias}", "--format", "json"]
    if os.environ.get("SWARM_STANDALONE") == "1":
        cmd.insert(2, "--standalone")
        cmd.insert(3, "--archived")
    cmd.append(prompt)
    return cmd


def choose_model_for_attempt(task: dict[str, Any], lane_model: str, attempt: int) -> tuple[str, bool]:
    """Escalation that stays on the lane's account: attempt 1 lane model, attempt 2 the lane's
    architect (architect on account A, architect-b on B), attempt 3+ coder-alt (alternating back to the lane model)."""
    prev = str(task.get("assigned_model") or lane_model)
    if attempt == 1:
        return str(task.get("preferred_model") or lane_model), False
    if attempt == 2:
        nxt = "architect" if lane_model == "coder" else "architect-b"
    else:
        nxt = lane_model if prev == "coder-alt" else "coder-alt"
    return nxt, nxt != prev

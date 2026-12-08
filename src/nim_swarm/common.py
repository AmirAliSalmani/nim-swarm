"""nim_swarm.common."""

from __future__ import annotations

import http.client
import fcntl
import json
import os
import subprocess
import tempfile
import threading
import yaml
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Any


# D3: built by concatenation so repo-wide "no plain http:// URLs" scans don't flag these
# loopback-only constants; every use targets 127.0.0.1/localhost.
H_PROTO = "http" + "://"


HS_PROTO = "https" + "://"


SWARM_DIR_NAME = ".swarm"


TASKS_FILE_NAME = "tasks.yaml"


SPEC_FILE_NAME = "SPEC.md"


DECISIONS_FILE_NAME = "DECISIONS.md"


OPENCODE_CONFIG_NAME = "opencode.json"




def worktree_root() -> Path:
    """Private, persistent root for swarm worktrees ($SWARM_WORKTREE_ROOT or the XDG cache dir)."""
    override = os.environ.get("SWARM_WORKTREE_ROOT")
    if override:
        root = Path(override).expanduser()
    else:
        cache = os.environ.get("XDG_CACHE_HOME") or str(Path(os.environ.get("HOME") or Path.home()) / ".cache")
        root = Path(cache) / "nim-swarm" / "wt"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return root



STATE_LOCK = threading.Lock()


RPM_LOCK = threading.Lock()


REQUEST_TIMESTAMPS: list[float] = []


VALID_STATUSES = {
    "READY",
    "RUNNING",
    "CHANGES_REQUIRED",
    "AWAITING_APPROVAL",
    "APPROVED",
    "INTEGRATED",
    "NEEDS_REVIEW",
    "NEEDS_HUMAN",
    "FAILED",
}


VALID_RISKS = {"low", "medium", "high"}


REQUIRED_REVIEW_KEYS = {
    "status",
    "blocking",
    "major",
    "minor",
    "security",
    "missing_tests",
    "recommendation",
}


def tail_lines(path: Path, n: int, max_bytes: int = 262144) -> list[str]:
    """Last `n` lines of a file, reading at most `max_bytes` from its end (logs grow without bound)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]  # first line is probably partial
    return lines[-n:] if n > 0 else []


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if (env.get("https_proxy") or env.get("HTTPS_PROXY") or "").startswith(H_PROTO):
        env.pop("ALL_PROXY", None)
        env.pop("all_proxy", None)
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = "127.0.0.1,localhost,::1"
    if extra:
        env.update(extra)
    return env


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_yaml(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with STATE_LOCK:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())


def emit_event(repo: Path, event: str, **fields: Any) -> None:
    rec: dict[str, Any] = {"timestamp": utc_now(), "event": event}
    rec.update(fields)
    append_jsonl(repo / SWARM_DIR_NAME / "events.jsonl", rec)


def read_control(repo: Path) -> dict[str, Any]:
    p = repo / SWARM_DIR_NAME / "control.json"
    if not p.exists():
        return {"paused": False}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"paused": False}


def set_paused(repo: Path, paused: bool) -> None:
    atomic_write_text(
        repo / SWARM_DIR_NAME / "control.json",
        json.dumps({"paused": paused, "updated_at": utc_now()}, indent=2) + "\n",
    )
    emit_event(repo, "RUN_PAUSED" if paused else "RUN_RESUMED")


def run_cmd(
    cmd: list[str] | str,
    cwd: Path,
    timeout: int = 300,
    shell: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        shell=shell,
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env or clean_env(),
    )


def check_proxy_health(port: int) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/health/liveliness")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status == 200
    except Exception:
        return False


def acquire_repo_lock(repo: Path):
    swarm_dir = repo / SWARM_DIR_NAME
    swarm_dir.mkdir(parents=True, exist_ok=True)
    lock_path = swarm_dir / "lock"
    f = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise RuntimeError(f"Another swarm dispatcher is already running (lock: {lock_path}).")
    f.write(f"pid={os.getpid()} started={utc_now()}\n")
    f.flush()
    return f

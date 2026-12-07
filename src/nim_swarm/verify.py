"""nim_swarm.verify."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from .common import SWARM_DIR_NAME, atomic_write_text, run_cmd, utc_now
from .gitops import git_head


def run_verify_cmds(wt: Path, verify_cmds: list[str], timeout: int = 180) -> tuple[bool, str, str]:
    logs: list[str] = []
    fail_parts: list[str] = []
    all_ok = True
    for cmd in verify_cmds:
        try:
            res = run_cmd(cmd, cwd=wt, timeout=timeout, shell=True)
            ok = res.returncode == 0
            out = (res.stdout + "\n" + res.stderr).strip()
        except subprocess.TimeoutExpired:
            ok = False
            out = f"TIMEOUT after {timeout}s"
            res = None
        status_lbl = "PASS" if ok else f"FAIL (rc={res.returncode if res else 'timeout'})"
        logs.append(f"$ {cmd}\n[{status_lbl}]\n{out}\n")
        if not ok:
            all_ok = False
            fail_parts.append(f"{cmd}::{out[:400]}")
    sig = hashlib.sha256("\n".join(fail_parts).encode("utf-8")).hexdigest()[:16] if fail_parts else ""
    return all_ok, "\n".join(logs), sig


def capture_baseline(repo: Path, doc: dict[str, Any]) -> dict[str, Any]:
    baseline_cmds = doc.get("baseline_cmds") or []
    head = git_head(repo)
    if not baseline_cmds:
        snap = {"timestamp": utc_now(), "commit": head, "commands": [], "all_passed": True}
    else:
        ok, log, sig = run_verify_cmds(repo, baseline_cmds, timeout=180)
        snap = {
            "timestamp": utc_now(),
            "commit": head,
            "commands": baseline_cmds,
            "all_passed": ok,
            "failure_sig": sig,
            "log_tail": log[-2000:],
        }
    atomic_write_text(repo / SWARM_DIR_NAME / "baseline.json", json.dumps(snap, indent=2) + "\n")
    return snap

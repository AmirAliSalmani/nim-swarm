"""nim_swarm.verify."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from .common import SWARM_DIR_NAME, atomic_write_text, run_cmd, utc_now
from .gitops import remove_worktree, worktree_path_for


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


def capture_baseline(repo: Path, doc: dict[str, Any], run_base: str) -> dict[str, Any]:
    """Run baseline_cmds on a clean checkout of `run_base`, so uncommitted local files cannot colour the result."""
    baseline_cmds = doc.get("baseline_cmds") or []
    snap: dict[str, Any] = {"timestamp": utc_now(), "commit": run_base, "commands": baseline_cmds, "all_passed": True}
    if baseline_cmds:
        # "_" cannot start a task id, so this never collides with a task worktree.
        wt = worktree_path_for(repo, "_baseline")
        remove_worktree(repo, wt)
        wt.parent.mkdir(parents=True, exist_ok=True)
        run_cmd(["git", "worktree", "prune"], cwd=repo, timeout=15)
        add = run_cmd(["git", "worktree", "add", "--detach", str(wt), run_base], cwd=repo, timeout=60)
        try:
            if add.returncode != 0:
                ok, log, sig = False, f"could not create baseline worktree: {add.stderr.strip()}", "worktree"
            else:
                ok, log, sig = run_verify_cmds(wt, baseline_cmds, timeout=180)
        finally:
            remove_worktree(repo, wt)
        snap.update(all_passed=ok, failure_sig=sig, log_tail=log[-2000:])
    atomic_write_text(repo / SWARM_DIR_NAME / "baseline.json", json.dumps(snap, indent=2) + "\n")
    return snap

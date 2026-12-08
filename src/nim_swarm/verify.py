"""nim_swarm.verify."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .common import SWARM_DIR_NAME, atomic_write_text, run_cmd, utc_now
from .gitops import remove_worktree, worktree_path_for


_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_HEX_RE = re.compile(r"0x[0-9a-fA-F]+")
_DUR_RE = re.compile(r"\b\d+(?:\.\d+)?(?:ms|s| seconds)\b")
SIG_TAIL_CHARS = 2000
DEFAULT_VERIFY_TIMEOUT = 180
DEFAULT_FINAL_VERIFY_TIMEOUT = 600


def failure_signature(failures: list[tuple[str, int, str]], worktree: Path) -> str:
    """A signature that stays equal for the same failure across attempts: paths, addresses,
    timestamps and durations are normalized away, and only the last 2000 chars count."""
    parts = []
    roots = {str(worktree), str(worktree.resolve())} - {""}
    for cmd, rc, output in failures:
        norm = output
        for root in sorted(roots, key=len, reverse=True):
            norm = norm.replace(root, "<WT>")
        norm = _TS_RE.sub("<TS>", norm)
        norm = _HEX_RE.sub("<HEX>", norm)
        norm = _DUR_RE.sub("<DUR>", norm)
        parts.append(f"{cmd}|{rc}|{norm[-SIG_TAIL_CHARS:]}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def run_verify_cmds(wt: Path, verify_cmds: list[str], timeout: int = 180) -> tuple[bool, str, str]:
    logs: list[str] = []
    failures: list[tuple[str, int, str]] = []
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
            failures.append((cmd, res.returncode if res else -1, out))
    sig = failure_signature(failures, wt) if failures else ""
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

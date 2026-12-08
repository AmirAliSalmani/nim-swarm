"""nim_swarm.tasks."""

from __future__ import annotations

import contextlib
import copy
import fcntl
import re
import threading
from collections.abc import Callable
import yaml
from pathlib import Path
from typing import Any

from .common import STATE_LOCK, SWARM_DIR_NAME, TASKS_FILE_NAME, VALID_RISKS, VALID_STATUSES, atomic_write_yaml
from .scope import scopes_overlap


TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def load_tasks_doc(repo: Path) -> dict[str, Any]:
    path = repo / TASKS_FILE_NAME
    if not path.exists():
        raise FileNotFoundError(f"Missing {TASKS_FILE_NAME} in {repo}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise ValueError(f"{TASKS_FILE_NAME} must be a YAML mapping with a 'tasks' list.")
    return data


def save_tasks_doc(repo: Path, doc: dict[str, Any]) -> None:
    with STATE_LOCK:
        atomic_write_yaml(repo / TASKS_FILE_NAME, doc)


def _positive_int_or_none(v: Any) -> bool:
    return v is None or (isinstance(v, int) and not isinstance(v, bool) and v > 0)


def validate_tasks_doc(doc: dict[str, Any], catalog: dict[str, Any] | None = None) -> list[str]:
    errors: list[str] = []
    tasks = doc.get("tasks") or []
    by_id: dict[str, dict[str, Any]] = {}
    known_skills = set((catalog or {}).get("skills", {}).keys())
    lower_ids: dict[str, str] = {}

    for key in ("review_max_diff_chars", "final_verify_timeout_seconds"):
        if not _positive_int_or_none(doc.get(key)):
            errors.append(f"{key} must be a positive integer (got {doc.get(key)!r}).")

    for idx, t in enumerate(tasks):
        if not isinstance(t, dict):
            errors.append(f"Task #{idx} is not a mapping.")
            continue
        tid = t.get("id")
        if not isinstance(tid, str) or not TASK_ID_RE.fullmatch(tid):
            errors.append(f"Task #{idx}: invalid id {tid!r} (use 1-64 chars of A-Z a-z 0-9 . _ -, starting with a letter or digit).")
            continue
        if tid in by_id:
            errors.append(f"Duplicate task id: {tid}")
            continue
        if tid.lower() in lower_ids:
            errors.append(f"{tid}: case-insensitive duplicate of {lower_ids[tid.lower()]} (both map to branch agent/{tid.lower()}).")
            continue
        lower_ids[tid.lower()] = tid
        by_id[tid] = t
        for req in ("title", "write_scope", "verify_cmds", "acceptance_criteria"):
            if not t.get(req):
                errors.append(f"{tid}: missing required non-empty field '{req}'.")
        for key in ("verify_timeout_seconds", "max_runtime_seconds"):
            if not _positive_int_or_none(t.get(key)):
                errors.append(f"{tid}: {key} must be a positive integer (got {t.get(key)!r}).")
        st = t.get("status", "READY")
        if st not in VALID_STATUSES:
            errors.append(f"{tid}: invalid status '{st}'.")
        rk = str(t.get("risk", "medium")).lower()
        if rk not in VALID_RISKS:
            errors.append(f"{tid}: invalid risk '{rk}' (expected low|medium|high).")
        if catalog is not None:
            for sk in t.get("skills") or []:
                if sk not in known_skills:
                    errors.append(f"{tid}: unknown skill '{sk}' (run 'sw skills' to see valid names).")

    in_deg = {tid: 0 for tid in by_id}
    adj: dict[str, list[str]] = {tid: [] for tid in by_id}
    for tid, t in by_id.items():
        for dep in t.get("depends_on") or []:
            if dep not in by_id:
                errors.append(f"{tid}: depends_on unknown task '{dep}'.")
            else:
                adj[dep].append(tid)
                in_deg[tid] += 1

    queue = [tid for tid, d in in_deg.items() if d == 0]
    visited = 0
    while queue:
        cur = queue.pop(0)
        visited += 1
        for nxt in adj[cur]:
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                queue.append(nxt)
    if visited != len(by_id):
        errors.append("Dependency graph contains a cycle.")

    def ancestors(tid: str) -> set[str]:
        seen: set[str] = set()
        stack = list(by_id[tid].get("depends_on") or [])
        while stack:
            cur = stack.pop()
            if cur in by_id and cur not in seen:
                seen.add(cur)
                stack.extend(by_id[cur].get("depends_on") or [])
        return seen

    anc_map = {tid: ancestors(tid) for tid in by_id}
    tids = list(by_id.keys())
    for i in range(len(tids)):
        for j in range(i + 1, len(tids)):
            a, b = tids[i], tids[j]
            if a in anc_map[b] or b in anc_map[a]:
                continue
            if "INTEGRATED" in (by_id[a].get("status"), by_id[b].get("status")):
                continue
            ov = scopes_overlap(by_id[a].get("write_scope") or [], by_id[b].get("write_scope") or [])
            if ov:
                errors.append(f"Parallel write_scope collision between {a} and {b}: {ov}.")
    return errors


class TaskStore:
    """The single read-modify-write path for tasks.yaml.

    Every write takes a process-wide RLock plus an exclusive flock on .swarm/state.lock,
    reloads tasks.yaml from disk, applies the change, and saves atomically, so concurrent
    worker threads and other `sw` processes never overwrite each other's updates.
    """

    _thread_lock = threading.RLock()
    _held = threading.local()

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.lock_path = repo / SWARM_DIR_NAME / "state.lock"

    @contextlib.contextmanager
    def _locked(self):
        # Re-entrant per thread: a nested flock on a second fd would deadlock against ourselves.
        if getattr(TaskStore._held, "depth", 0):
            TaskStore._held.depth += 1
            try:
                yield
            finally:
                TaskStore._held.depth -= 1
            return
        with TaskStore._thread_lock:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.lock_path, "a", encoding="utf-8") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                TaskStore._held.depth = 1
                try:
                    yield
                finally:
                    TaskStore._held.depth = 0
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    def read(self) -> dict[str, Any]:
        return copy.deepcopy(load_tasks_doc(self.repo))

    def get(self, tid: str) -> dict[str, Any]:
        for t in self.read()["tasks"]:
            if t.get("id") == tid:
                return t
        raise KeyError(f"Task '{tid}' not found.")

    def update_doc(self, fn: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._locked():
            doc = load_tasks_doc(self.repo)
            fn(doc)
            atomic_write_yaml(self.repo / TASKS_FILE_NAME, doc)
            return copy.deepcopy(doc)

    def update(self, tid: str, **fields: Any) -> dict[str, Any]:
        found: dict[str, Any] = {}

        def apply(doc: dict[str, Any]) -> None:
            for t in doc["tasks"]:
                if t.get("id") == tid:
                    t.update(copy.deepcopy(fields))
                    found.update(copy.deepcopy(t))
                    return
            raise KeyError(f"Task '{tid}' not found.")

        self.update_doc(apply)
        return found

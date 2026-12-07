"""Shared test harness: drives the real CLI against throwaway git repos.

Agents are replaced by tests/fixtures/bin/opencode (driven by a JSON plan) and
the LiteLLM proxy by tests/fixtures/fake_litellm.py. Nothing touches the real
$HOME, the real proxy, or the network.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
SWARM_ENTRY = [sys.executable, "-m", "nim_swarm"]

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}

APPROVE_REVIEW = {
    "status": "APPROVE",
    "blocking": [],
    "major": [],
    "minor": [],
    "security": [],
    "missing_tests": [],
    "recommendation": "MERGE",
}

REJECT_REVIEW = dict(APPROVE_REVIEW, status="CHANGES_REQUIRED", blocking=["fix it"], recommendation="REVISE")


def base_env(tmp: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(GIT_ENV)
    home = tmp / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env["PATH"] = f"{FIXTURES / 'bin'}{os.pathsep}{env.get('PATH', '')}"
    env["SWARM_SKILLS_DIRS"] = str(tmp / "noskills")
    env["LITELLM_MASTER_KEY"] = "test"
    env["SWARM_PROXY_PORT"] = "1"  # nothing listens; tests that need a reviewer override it
    env["FAKE_OC_PLAN"] = str(tmp / "oc_plan.json")
    env["PYTHONPATH"] = str(ROOT / "src")
    env["SWARM_WORKTREE_ROOT"] = str(tmp / "wt")
    env.pop("SWARM_EXTRA_SKILLS_DIR", None)
    return env


def git(repo: Path, *args: str, check: bool = True) -> str:
    res = subprocess.run(
        ["git", *args], cwd=str(repo), text=True, capture_output=True, env=base_env(repo.parent)
    )
    if check and res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {res.stderr}")
    return res.stdout.strip()


def make_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".swarm/\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def write_tasks(repo: Path, tasks: list[dict[str, Any]], commit: bool = True, **doc_fields: Any) -> None:
    doc: dict[str, Any] = {
        "contract_version": 1,
        "spec_status": "NORMAL",
        "baseline_cmds": [],
        "final_verify_cmds": [],
    }
    doc.update(doc_fields)
    full = []
    for t in tasks:
        d = {"status": "READY", "risk": "low", "depends_on": [], "acceptance_criteria": ["x"], "max_attempts": 3}
        d.update(t)
        full.append(d)
    doc["tasks"] = full
    (repo / "tasks.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    if commit:
        git(repo, "add", "tasks.yaml")
        git(repo, "commit", "-qm", "tasks")


def add_task(repo: Path, task: dict[str, Any], commit: bool = True) -> None:
    doc = yaml.safe_load((repo / "tasks.yaml").read_text(encoding="utf-8"))
    d = {"status": "READY", "risk": "low", "depends_on": [], "acceptance_criteria": ["x"], "max_attempts": 3}
    d.update(task)
    doc["tasks"].append(d)
    (repo / "tasks.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    if commit:
        git(repo, "add", "tasks.yaml")
        git(repo, "commit", "-qm", f"add {task['id']}")


def swarm_cmd(*args: str) -> list[str]:
    return [*SWARM_ENTRY, *args]


def swarm_env(repo: Path, env: dict[str, str] | None = None, plan: dict[str, Any] | None = None) -> dict[str, str]:
    full = base_env(repo.parent)
    plan_path = Path(full["FAKE_OC_PLAN"])
    if plan is not None:
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
    elif not plan_path.exists():
        plan_path.write_text("{}", encoding="utf-8")
    if env:
        full.update(env)
    return full


def run_swarm(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    plan: dict[str, Any] | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        swarm_cmd(*args),
        cwd=str(repo),
        text=True,
        capture_output=True,
        timeout=timeout,
        env=swarm_env(repo, env, plan),
    )


def tasks_by_id(repo: Path) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load((repo / "tasks.yaml").read_text(encoding="utf-8"))
    return {t["id"]: t for t in doc["tasks"]}


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def events(repo: Path) -> list[dict[str, Any]]:
    return _jsonl(repo / ".swarm" / "events.jsonl")


def metrics(repo: Path) -> list[dict[str, Any]]:
    return _jsonl(repo / ".swarm" / "metrics.jsonl")


def worktree_paths(repo: Path) -> list[Path]:
    out = git(repo, "worktree", "list", "--porcelain", check=False)
    paths = [Path(l[len("worktree "):]) for l in out.splitlines() if l.startswith("worktree ")]
    return [p for p in paths if p.resolve() != repo.resolve()]


def cleanup_worktrees(repo: Path) -> None:
    if not repo.exists():
        return
    parents = set()
    for p in worktree_paths(repo):
        parents.add(p.parent)
        shutil.rmtree(p, ignore_errors=True)
    git(repo, "worktree", "prune", check=False)
    for parent in parents:
        try:
            parent.rmdir()
        except OSError:
            pass


class FakeLLM:
    def __init__(self, proc: subprocess.Popen, port: int, log: Path):
        self.proc = proc
        self.port = port
        self.log = log

    def requests(self) -> list[dict[str, Any]]:
        return _jsonl(self.log)

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def start_fake_litellm(tmp: Path, contents: list[str]) -> FakeLLM:
    script = tmp / "llm_script.json"
    log = tmp / "llm_requests.jsonl"
    portfile = tmp / "llm_port"
    script.write_text(json.dumps(contents), encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(FIXTURES / "fake_litellm.py"), "--script", str(script), "--log", str(log), "--portfile", str(portfile)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        if portfile.exists() and portfile.read_text().strip():
            return FakeLLM(proc, int(portfile.read_text().strip()), log)
        time.sleep(0.05)
    proc.kill()
    raise RuntimeError("fake LiteLLM did not start")


def update_doc(repo: Path, commit: bool = True, **fields: Any) -> None:
    doc = yaml.safe_load((repo / "tasks.yaml").read_text(encoding="utf-8"))
    doc.update(fields)
    (repo / "tasks.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    if commit:
        git(repo, "add", "tasks.yaml")
        git(repo, "commit", "-qm", "update doc")


def commit_file(repo: Path, rel: str, content: str) -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    git(repo, "add", rel)
    git(repo, "commit", "-qm", f"edit {rel}")
    return git(repo, "rev-parse", "HEAD")

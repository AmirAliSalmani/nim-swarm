import json
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.helpers import (
    REJECT_REVIEW,
    cleanup_worktrees,
    commit_file,
    git,
    make_repo,
    run_swarm,
    start_fake_litellm,
    tasks_by_id,
    write_tasks,
)


def set_task(repo, tid, **fields):
    p = repo / "tasks.yaml"
    doc = yaml.safe_load(p.read_text())
    for t in doc["tasks"]:
        if t["id"] == tid:
            t.update(fields)
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


class CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)

    def tearDown(self):
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()


class ApproveTest(CliCase):
    def setUp(self):
        super().setUp()
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}])
        self.base = git(self.repo, "rev-parse", "HEAD")

    def test_approve_rejects_after_scope_reset(self):
        llm = start_fake_litellm(self.tmp, [json.dumps(REJECT_REVIEW)])
        try:
            env = {"SWARM_PROXY_PORT": str(llm.port)}
            run_swarm(self.repo, "run", "--once", env=env, plan={"A": {"write": {"src/a.py": "A\n"}}})
            self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "CHANGES_REQUIRED")
            run_swarm(self.repo, "run", "--once", env=env, plan={"A": {"write": {"evil.py": "x\n"}}})
        finally:
            llm.stop()
        res = run_swarm(self.repo, "approve", "A")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)

    def test_approve_rejects_commit_not_on_branch(self):
        git(self.repo, "branch", "agent/a")
        git(self.repo, "checkout", "-q", "-b", "other")
        stray = commit_file(self.repo, "stray.txt", "x\n")
        git(self.repo, "checkout", "-q", "main")
        set_task(self.repo, "A", status="NEEDS_HUMAN", branch="agent/a", commit_hash=stray, base_commit=self.base)
        res = run_swarm(self.repo, "approve", "A")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("no verified commit on agent/a", res.stdout + res.stderr)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "NEEDS_HUMAN")

    def test_approve_rejects_empty_branch(self):
        git(self.repo, "branch", "agent/a")
        set_task(self.repo, "A", status="AWAITING_APPROVAL", branch="agent/a", commit_hash=self.base, base_commit=self.base)
        res = run_swarm(self.repo, "approve", "A")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)

    def test_merge_skips_task_with_empty_branch(self):
        git(self.repo, "branch", "agent/a")
        set_task(self.repo, "A", status="APPROVED", branch="agent/a", commit_hash=self.base, base_commit=self.base)
        res = run_swarm(self.repo, "merge")
        self.assertIn("skipping A", res.stdout)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED")


if __name__ == "__main__":
    unittest.main()

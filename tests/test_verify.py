import tempfile
import unittest
from pathlib import Path

from tests.helpers import cleanup_worktrees, events, make_repo, run_swarm, tasks_by_id, worktree_paths, write_tasks

TASK = {"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}
PLAN = {"A": {"write": {"src/a.py": "A\n"}}}


class BaselineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)

    def tearDown(self):
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def test_failing_baseline_blocks_run(self):
        write_tasks(self.repo, [TASK], baseline_cmds=["false"])
        res = run_swarm(self.repo, "run", "--skip-review", plan=PLAN)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 3, out)
        self.assertIn("BASELINE FAILED", out)
        self.assertNotIn("TASK_STARTED", [e["event"] for e in events(self.repo)])
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "READY")

    def test_allow_failing_baseline_flag(self):
        write_tasks(self.repo, [TASK], baseline_cmds=["false"])
        res = run_swarm(self.repo, "run", "--skip-review", "--allow-failing-baseline", plan=PLAN)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED")

    def test_baseline_ignores_uncommitted_main_changes(self):
        write_tasks(self.repo, [TASK], baseline_cmds=["test ! -f dirty.txt"])
        (self.repo / "dirty.txt").write_text("local scratch\n")
        res = run_swarm(self.repo, "run", "--skip-review", plan=PLAN)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("baseline", [p.name for p in worktree_paths(self.repo)])


if __name__ == "__main__":
    unittest.main()

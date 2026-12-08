import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT, cleanup_worktrees, events, make_repo, run_swarm, tasks_by_id, worktree_paths, write_tasks

sys.path.insert(0, str(ROOT / "src"))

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


class FailureSignatureTest(unittest.TestCase):
    TB = ("F\n======\nFAIL: test_{name} (tests.test_x.T)\n------\nTraceback (most recent call last):\n"
          '  File "{wt}/tests/test_x.py", line 7, in test_{name}\n    self.assertEqual(1, 2)\n'
          "AssertionError: 1 != 2\n\n------\nRan 1 test in {dur}s\n\nFAILED (failures=1)\n")

    def sig(self, name="a", wt="/tmp/wt1", dur="0.001"):
        from nim_swarm.verify import failure_signature
        return failure_signature([("python -m unittest", 1, self.TB.format(name=name, wt=wt, dur=dur))], Path(wt))

    def test_different_failures_differ(self):
        self.assertNotEqual(self.sig(name="a"), self.sig(name="b"))

    def test_duration_ignored(self):
        self.assertEqual(self.sig(dur="0.001"), self.sig(dur="0.004"))

    def test_worktree_path_ignored(self):
        self.assertEqual(self.sig(wt="/tmp/wt1/repo-1/a"), self.sig(wt="/home/u/.cache/nim-swarm/wt/x/a"))

    def test_hex_and_timestamps_ignored(self):
        from nim_swarm.verify import failure_signature
        a = failure_signature([("c", 1, "obj at 0x7f00aa 2026-12-08T10:00:01Z took 12ms")], Path("/w"))
        b = failure_signature([("c", 1, "obj at 0x7f11bb 2026-12-09T11:22:33.5+00:00 took 340ms")], Path("/w"))
        self.assertEqual(a, b)
        self.assertEqual(len(a), 16)

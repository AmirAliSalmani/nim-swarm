"""End-to-end regressions for the bugs reproduced in the diagnosis (C1, C2, C3, H1b, H2)."""

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    add_task,
    cleanup_worktrees,
    git,
    make_repo,
    run_swarm,
    tasks_by_id,
    worktree_paths,
    write_tasks,
)


class RegressionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)

    def tearDown(self):
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def run_ok(self, *args, plan=None):
        res = run_swarm(self.repo, *args, plan=plan)
        self.assertIn(res.returncode, (0, 2), res.stdout + res.stderr)
        return res

    @unittest.expectedFailure
    def test_dependent_task_sees_dependency_code(self):  # C1
        write_tasks(self.repo, [
            {"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]},
            {"id": "B", "title": "b", "depends_on": ["A"], "write_scope": ["src/b.py"], "verify_cmds": ["true"]},
        ])
        plan = {"A": {"write": {"src/a.py": "A = 1\n"}},
                "B": {"write": {"src/b.py": "a_present=@exists:src/a.py\n"}}}
        self.run_ok("run", "--skip-review", plan=plan)
        self.assertEqual(git(self.repo, "show", "agent/b:src/b.py"), "a_present=yes")

    @unittest.expectedFailure
    def test_second_merge_keeps_first(self):  # C2
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}])
        plan = {"A": {"write": {"src/a.py": "A = 1\n"}}, "C": {"write": {"src/c.py": "C = 1\n"}}}
        self.run_ok("run", "--skip-review", plan=plan)
        self.assertEqual(run_swarm(self.repo, "merge").returncode, 0)
        add_task(self.repo, {"id": "C", "title": "c", "write_scope": ["src/c.py"], "verify_cmds": ["true"]})
        self.run_ok("run", "--skip-review")
        self.assertEqual(run_swarm(self.repo, "merge").returncode, 0)
        files = git(self.repo, "ls-tree", "-r", "--name-only", "swarm/integration").split()
        self.assertIn("src/a.py", files)
        self.assertIn("src/c.py", files)

    @unittest.expectedFailure
    def test_verify_artifacts_not_committed(self):  # C3
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"],
                                 "verify_cmds": ["mkdir -p build && echo x > build/out.txt"]}])
        self.run_ok("run", "--skip-review", plan={"A": {"write": {"src/a.py": "A = 1\n"}}})
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED")
        files = git(self.repo, "ls-tree", "-r", "--name-only", "agent/a").split()
        self.assertNotIn("build/out.txt", files)

    @unittest.expectedFailure
    def test_followup_task_may_touch_integrated_files(self):  # H1b
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}])
        self.run_ok("run", "--skip-review", plan={"A": {"write": {"src/a.py": "A = 1\n"}}})
        self.assertEqual(run_swarm(self.repo, "merge").returncode, 0)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "INTEGRATED")
        add_task(self.repo, {"id": "A2", "title": "a2", "write_scope": ["src/a.py"], "verify_cmds": ["true"]})
        res = run_swarm(self.repo, "validate")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    @unittest.expectedFailure
    def test_missing_worktree_dir_recovers(self):  # H2
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["false"]}])
        plan = {"A": {"write": {"src/a.py": "A = 1\n"}}}
        self.run_ok("run", "--once", "--skip-review", plan=plan)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "CHANGES_REQUIRED")
        for p in worktree_paths(self.repo):
            shutil.rmtree(p)
        res = run_swarm(self.repo, "run", "--once", "--skip-review")
        self.assertNotIn("SWARM ERROR", res.stderr)
        self.assertNotEqual(tasks_by_id(self.repo)["A"]["status"], "RUNNING")


if __name__ == "__main__":
    unittest.main()

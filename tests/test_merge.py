import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    add_task,
    cleanup_worktrees,
    commit_file,
    git,
    make_repo,
    run_swarm,
    tasks_by_id,
    update_doc,
    write_tasks,
)

PLAN = {
    "A": {"write": {"src/a.py": "A = 1\n"}},
    "B": {"write": {"src/b.py": "B = 1\n"}},
    "C": {"write": {"src/c.py": "C = 1\n"}},
}


def task(tid, scope=None):
    return {"id": tid, "title": tid.lower(), "write_scope": [scope or f"src/{tid.lower()}.py"], "verify_cmds": ["true"]}


class MergeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)

    def tearDown(self):
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def sw(self, *args):
        return run_swarm(self.repo, *args, plan=PLAN)

    def integ_files(self):
        return git(self.repo, "ls-tree", "-r", "--name-only", "swarm/integration").split()

    def integ_tip(self):
        return git(self.repo, "rev-parse", "swarm/integration")

    def test_failed_final_verify_leaves_integration_unchanged(self):
        write_tasks(self.repo, [task("A")])
        self.sw("run", "--skip-review")
        self.assertEqual(self.sw("merge").returncode, 0)
        tip = self.integ_tip()
        add_task(self.repo, task("C"))
        self.sw("run", "--skip-review")
        update_doc(self.repo, final_verify_cmds=["false"])
        res = self.sw("merge")
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertNotIn("src/c.py", self.integ_files())
        self.assertIn(tip, git(self.repo, "rev-list", "swarm/integration").split())
        self.assertEqual(tasks_by_id(self.repo)["C"]["status"], "APPROVED")

    def test_merge_conflict_rolls_back_and_flags_task(self):
        write_tasks(self.repo, [task("B"), task("A", "src/x.py")])
        plan = dict(PLAN, A={"write": {"src/x.py": "from A\n"}})
        run_swarm(self.repo, "run", "--skip-review", plan=plan)
        commit_file(self.repo, "src/x.py", "from main\n")
        head = git(self.repo, "rev-parse", "HEAD")
        res = run_swarm(self.repo, "merge", plan=plan)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("A", res.stdout)
        tasks = tasks_by_id(self.repo)
        self.assertEqual(tasks["A"]["status"], "NEEDS_HUMAN")
        self.assertIn("merge conflict on swarm/integration", tasks["A"]["last_feedback"])
        self.assertEqual(tasks["B"]["status"], "APPROVED")
        self.assertEqual(self.integ_tip(), head)
        self.assertNotIn("src/b.py", self.integ_files())

    def test_merge_syncs_new_main_commits(self):
        write_tasks(self.repo, [task("A")])
        self.sw("run", "--skip-review")
        self.assertEqual(self.sw("merge").returncode, 0)
        commit_file(self.repo, "README", "hello\n")
        res = self.sw("merge")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("README", self.integ_files())
        self.assertIn("src/a.py", self.integ_files())

    def test_rebuild_reintegrates_everything(self):
        write_tasks(self.repo, [task("A")])
        self.sw("run", "--skip-review")
        self.assertEqual(self.sw("merge").returncode, 0)
        res = self.sw("merge", "--rebuild")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("src/a.py", self.integ_files())
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "INTEGRATED")

    def test_failed_rebuild_keeps_integration(self):
        write_tasks(self.repo, [task("A")])
        self.sw("run", "--skip-review")
        self.assertEqual(self.sw("merge").returncode, 0)
        tip = self.integ_tip()
        update_doc(self.repo, final_verify_cmds=["false"])
        res = self.sw("merge", "--rebuild")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertEqual(self.integ_tip(), tip)
        self.assertIn("src/a.py", self.integ_files())
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "INTEGRATED")


if __name__ == "__main__":
    unittest.main()

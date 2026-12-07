import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    APPROVE_REVIEW,
    cleanup_worktrees,
    git,
    make_repo,
    run_swarm,
    start_fake_litellm,
    tasks_by_id,
    write_tasks,
)


class HappyPathTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.llm = start_fake_litellm(self.tmp, [json.dumps(APPROVE_REVIEW)])

    def tearDown(self):
        self.llm.stop()
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def test_two_independent_tasks_approved_and_merged(self):
        write_tasks(self.repo, [
            {"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]},
            {"id": "B", "title": "b", "write_scope": ["src/b.py"], "verify_cmds": ["true"]},
        ])
        main_before = git(self.repo, "rev-parse", "main")
        plan = {"A": {"write": {"src/a.py": "A = 1\n"}}, "B": {"write": {"src/b.py": "B = 1\n"}}}
        env = {"SWARM_PROXY_PORT": str(self.llm.port)}

        res = run_swarm(self.repo, "run", "--max-workers", "2", env=env, plan=plan)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        tasks = tasks_by_id(self.repo)
        self.assertEqual(tasks["A"]["status"], "APPROVED")
        self.assertEqual(tasks["B"]["status"], "APPROVED")

        res = run_swarm(self.repo, "merge", env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        files = git(self.repo, "ls-tree", "-r", "--name-only", "swarm/integration").split()
        self.assertIn("src/a.py", files)
        self.assertIn("src/b.py", files)
        self.assertEqual(git(self.repo, "rev-parse", "main"), main_before)


if __name__ == "__main__":
    unittest.main()

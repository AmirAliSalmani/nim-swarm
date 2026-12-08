import json
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    APPROVE_REVIEW,
    REJECT_REVIEW,
    ROOT,
    cleanup_worktrees,
    git,
    make_repo,
    metrics,
    run_swarm,
    start_fake_litellm,
    tasks_by_id,
    worktree_paths,
    write_tasks,
)

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.review import finalize_after_review  # noqa: E402


class FinalizeTableTest(unittest.TestCase):
    def test_table(self):
        cases = [
            (("APPROVE", "high", 1, 3), "AWAITING_APPROVAL"),
            (("APPROVE", "medium", 1, 3), "APPROVED"),
            (("APPROVE", "low", 3, 3), "APPROVED"),
            (("NEEDS_REVIEW", "low", 1, 3), "NEEDS_REVIEW"),
            (("CHANGES_REQUIRED", "low", 1, 3), "CHANGES_REQUIRED"),
            (("CHANGES_REQUIRED", "high", 3, 3), "NEEDS_HUMAN"),
        ]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertEqual(finalize_after_review(*args), want)


JUDGE_A = json.dumps({"winner": "A", "rationale": "A is cleaner", "blocking_issues": []})


class RaceCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.llm = None

    def tearDown(self):
        if self.llm:
            self.llm.stop()
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def race(self, task_fields, plan, script):
        write_tasks(self.repo, [dict({"id": "R", "title": "r", "write_scope": ["src/r.py"], "verify_cmds": ["true"]},
                                     **task_fields)])
        self.llm = start_fake_litellm(self.tmp, [json.dumps(s) if isinstance(s, dict) else s for s in script])
        res = run_swarm(self.repo, "race", "R", env={"SWARM_PROXY_PORT": str(self.llm.port)}, plan=plan)
        return res, tasks_by_id(self.repo)["R"]


PASS_A = {"write": {"src/r.py": "A\n"}}
PASS_B = {"write": {"src/r.py": "B\n"}}


class RaceGateTest(RaceCase):
    def test_race_single_pass_high_risk_awaits_approval(self):
        res, r = self.race({"risk": "high"}, {"R@coder": PASS_A, "R@coder-alt": {}}, [APPROVE_REVIEW])
        self.assertEqual(r["status"], "AWAITING_APPROVAL", res.stdout + res.stderr)
        self.assertEqual(int(r["attempts"]), 1)

    def test_race_two_pass_judge_then_review_rejects(self):
        res, r = self.race({}, {"R@coder": PASS_A, "R@coder-alt": PASS_B}, [JUDGE_A, REJECT_REVIEW])
        out = res.stdout + res.stderr
        self.assertEqual(r["status"], "CHANGES_REQUIRED", out)
        self.assertEqual(len(self.llm.requests()), 2, "judge then independent review")
        rows = [m for m in metrics(self.repo) if m["task_id"] == "R"]
        self.assertEqual(sorted(m["worker"] for m in rows), ["race-A", "race-B"])

    def test_race_candidate_timeout_handled(self):
        plan = {"R@coder": PASS_A, "R@coder-alt": dict(PASS_B, sleep=10)}
        res, r = self.race({"max_runtime_seconds": 2}, plan, [APPROVE_REVIEW])
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(r["status"], "APPROVED", out)
        self.assertEqual(r["branch"], "race/r-a")
        rows = {m["worker"]: m for m in metrics(self.repo) if m["task_id"] == "R"}
        self.assertTrue(rows["race-B"]["timed_out"])

    def test_race_cleans_loser(self):
        res, r = self.race({}, {"R@coder": PASS_A, "R@coder-alt": PASS_B}, [JUDGE_A, APPROVE_REVIEW])
        out = res.stdout + res.stderr
        self.assertEqual(r["status"], "APPROVED", out)
        names = [p.name for p in worktree_paths(self.repo)]
        self.assertNotIn("race-r-b", names)
        self.assertEqual(git(self.repo, "branch", "--list", "race/r-b"), "")
        res = run_swarm(self.repo, "merge", env={"SWARM_PROXY_PORT": str(self.llm.port)})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("race-r-a", [p.name for p in worktree_paths(self.repo)])


if __name__ == "__main__":
    unittest.main()


class RaceGuardTest(RaceCase):
    def test_race_refuses_integrated_task(self):
        res, r = self.race({"status": "INTEGRATED"}, {"R@coder": PASS_A, "R@coder-alt": PASS_B}, [APPROVE_REVIEW])
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("cannot race task in status INTEGRATED", res.stdout + res.stderr)
        self.assertEqual(r["status"], "INTEGRATED")
        self.assertEqual(self.llm.requests(), [])

    def test_race_refuses_unapproved_dependency(self):
        from tests.helpers import add_task
        res, _ = self.race({}, {"R@coder": PASS_A}, [APPROVE_REVIEW])  # sets up repo + llm; R approved
        add_task(self.repo, {"id": "H", "title": "h", "write_scope": ["src/h.py"], "verify_cmds": ["true"],
                             "status": "AWAITING_APPROVAL", "risk": "high"})
        add_task(self.repo, {"id": "D", "title": "d", "write_scope": ["src/d.py"], "verify_cmds": ["true"],
                             "depends_on": ["H"]})
        res = run_swarm(self.repo, "race", "D", env={"SWARM_PROXY_PORT": str(self.llm.port)},
                        plan={"D@coder": {"write": {"src/d.py": "D\n"}}})
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("dependencies not approved", res.stdout + res.stderr)
        self.assertEqual(tasks_by_id(self.repo)["D"]["status"], "READY")

    def test_race_internal_error_releases_task(self):
        from nim_swarm import gitops  # noqa: F401
        write_tasks(self.repo, [{"id": "R", "title": "r", "write_scope": ["src/r.py"], "verify_cmds": ["true"]}])
        top = Path(git(self.repo, "rev-parse", "--show-toplevel"))
        from unittest import mock
        with mock.patch.dict("os.environ", {"SWARM_WORKTREE_ROOT": str(self.tmp / "wt")}):
            blocker = gitops.worktree_path_for(top, "race-r-a")
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_text("not a dir\n")
        self.llm = start_fake_litellm(self.tmp, [json.dumps(APPROVE_REVIEW)])
        res = run_swarm(self.repo, "race", "R", env={"SWARM_PROXY_PORT": str(self.llm.port)},
                        plan={"R@coder": PASS_A, "R@coder-alt": PASS_B})
        r = tasks_by_id(self.repo)["R"]
        self.assertNotEqual(res.returncode, 0)
        self.assertNotEqual(r["status"], "RUNNING", res.stdout + res.stderr)
        self.assertEqual(int(r.get("attempts") or 0), 0)
        self.assertIn("internal error", r["last_feedback"])

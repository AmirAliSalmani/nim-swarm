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


class GateTighteningTest(CliCase):
    def test_retry_refuses_integrated(self):
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"],
                                 "status": "INTEGRATED"}])
        res = run_swarm(self.repo, "retry", "A")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("cannot retry task in status INTEGRATED", res.stdout + res.stderr)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "INTEGRATED")

    def test_retry_allowed_from_needs_human(self):
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"],
                                 "status": "NEEDS_HUMAN", "attempts": 3}])
        self.assertEqual(run_swarm(self.repo, "retry", "A").returncode, 0)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "CHANGES_REQUIRED")

    def test_verify_timeout_respected(self):
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["sleep 3"],
                                 "verify_timeout_seconds": 1, "max_attempts": 1}])
        run_swarm(self.repo, "run", "--skip-review", plan={"A": {"write": {"src/a.py": "A\n"}}})
        a = tasks_by_id(self.repo)["A"]
        self.assertNotIn(a["status"], ("APPROVED", "AWAITING_APPROVAL"))
        self.assertIn("TIMEOUT after 1s", a["last_feedback"])

    def test_skip_review_medium_risk_awaits_approval(self):
        from tests.helpers import events
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"],
                                 "risk": "medium"}])
        run_swarm(self.repo, "run", "--skip-review", plan={"A": {"write": {"src/a.py": "A\n"}}})
        a = tasks_by_id(self.repo)["A"]
        self.assertEqual(a["status"], "AWAITING_APPROVAL")
        self.assertEqual(a["review"], {"skipped": True})
        self.assertIn("REVIEW_SKIPPED", [e["event"] for e in events(self.repo)])

    def test_invalid_timeout_rejected_by_validate(self):
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"],
                                 "verify_timeout_seconds": 0}], final_verify_timeout_seconds="ten")
        res = run_swarm(self.repo, "validate")
        out = res.stdout + res.stderr
        self.assertNotEqual(res.returncode, 0, out)
        self.assertIn("verify_timeout_seconds", out)
        self.assertIn("final_verify_timeout_seconds", out)


class DiagnosticsTest(unittest.TestCase):
    def test_tail_lines_large_file(self):
        import sys
        import time
        from tests.helpers import ROOT
        sys.path.insert(0, str(ROOT / "src"))
        from nim_swarm.common import tail_lines
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "big.jsonl"
            with open(p, "w") as f:
                line = "x" * 99 + "\n"
                for _ in range(100_000):
                    f.write(line)
                for i in range(5):
                    f.write(f"last-{i}\n")
            t0 = time.monotonic()
            out = tail_lines(p, 5)
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertEqual(out, [f"last-{i}" for i in range(5)])
            self.assertEqual(tail_lines(Path(d) / "missing", 5), [])

    def test_debug_env_prints_traceback(self):
        import subprocess
        from tests.helpers import swarm_cmd, swarm_env
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(Path(d))
            env = swarm_env(repo, env={"SWARM_DEBUG": "1"})
            res = subprocess.run(swarm_cmd("validate"), cwd=str(repo), env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("SWARM ERROR:", res.stderr)
            self.assertIn("Traceback", res.stderr)
            env.pop("SWARM_DEBUG")
            res = subprocess.run(swarm_cmd("validate"), cwd=str(repo), env=env, capture_output=True, text=True, timeout=30)
            self.assertNotIn("Traceback", res.stderr)


class InitTemplateTest(unittest.TestCase):
    def test_init_writes_template_with_port(self):
        from tests.helpers import ROOT
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(Path(d))
            res = run_swarm(repo, "init", env={"SWARM_PROXY_PORT": "4555"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            cfg = json.loads((repo / "opencode.json").read_text())
            prov = cfg["provider"]["nim-proxy"]
            self.assertIn(":4555/", prov["options"]["baseURL"])
            self.assertIn("architect-b", prov["models"])
            self.assertNotIn("model", cfg)
            self.assertFalse((ROOT / "opencode" / "opencode.example.json").exists())

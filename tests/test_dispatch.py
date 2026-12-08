import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    ROOT,
    add_task,
    cleanup_worktrees,
    git,
    make_repo,
    metrics,
    run_swarm,
    tasks_by_id,
    write_tasks,
)

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm import gitops  # noqa: E402


class RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)

    def tearDown(self):
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def commit_file(self, rel, content, branch=None):
        if branch:
            git(self.repo, "checkout", "-q", branch)
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        git(self.repo, "add", rel)
        git(self.repo, "commit", "-qm", f"edit {rel}")
        return git(self.repo, "rev-parse", "HEAD")


class ResolveRunBaseTest(RepoCase):
    def test_resolve_base_without_integration_is_head(self):
        self.assertEqual(gitops.resolve_run_base(self.repo), git(self.repo, "rev-parse", "HEAD"))

    def test_resolve_base_prefers_integration_ahead_of_head(self):
        git(self.repo, "branch", "swarm/integration")
        tip = self.commit_file("x.txt", "1", branch="swarm/integration")
        git(self.repo, "checkout", "-q", "main")
        self.assertEqual(gitops.resolve_run_base(self.repo), tip)

    def test_resolve_base_head_ahead_of_integration(self):
        git(self.repo, "branch", "swarm/integration")
        head = self.commit_file("y.txt", "1")
        self.assertEqual(gitops.resolve_run_base(self.repo), head)

    def test_resolve_base_diverged_raises(self):
        git(self.repo, "branch", "swarm/integration")
        self.commit_file("x.txt", "1", branch="swarm/integration")
        git(self.repo, "checkout", "-q", "main")
        self.commit_file("y.txt", "1")
        with self.assertRaisesRegex(RuntimeError, "diverged"):
            gitops.resolve_run_base(self.repo)

    def test_resolve_base_detached_head(self):
        head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "--detach")
        self.assertEqual(gitops.resolve_run_base(self.repo), head)

    def test_branch_contains(self):
        c = git(self.repo, "rev-parse", "HEAD")
        later = self.commit_file("z.txt", "1")
        self.assertTrue(gitops.branch_contains(self.repo, "main", c))
        git(self.repo, "branch", "old", c)
        self.assertFalse(gitops.branch_contains(self.repo, "old", later))


class DependencyTest(RepoCase):
    def test_dependency_conflict_marks_needs_human(self):
        write_tasks(self.repo, [
            {"id": "A", "title": "a", "write_scope": ["src/x.py"], "verify_cmds": ["true"]},
            {"id": "B", "title": "b", "depends_on": ["A"], "write_scope": ["src/b.py"], "verify_cmds": ["true"]},
        ])
        plan = {"A": {"write": {"src/x.py": "from A\n"}}, "B": {"write": {"src/b.py": "B\n"}}}
        res = run_swarm(self.repo, "run", "--once", "--skip-review", plan=plan)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED", res.stdout + res.stderr)
        self.commit_file("src/x.py", "from main\n")
        run_swarm(self.repo, "run", "--skip-review")
        b = tasks_by_id(self.repo)["B"]
        self.assertEqual(b["status"], "NEEDS_HUMAN")
        self.assertIn("dependency merge conflict", b["last_feedback"])
        self.assertEqual(int(b.get("attempts") or 0), 0)

    def test_dependent_scope_excludes_dependency_files(self):
        write_tasks(self.repo, [
            {"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]},
            {"id": "B", "title": "b", "depends_on": ["A"], "write_scope": ["src/b.py"], "verify_cmds": ["true"]},
        ])
        plan = {"A": {"write": {"src/a.py": "A\n"}}, "B": {"write": {"src/b.py": "B\n"}}}
        run_swarm(self.repo, "run", "--skip-review", plan=plan)
        b_rows = [m for m in metrics(self.repo) if m["task_id"] == "B"]
        self.assertEqual(b_rows[-1]["changed_files"], ["src/b.py"])
        self.assertEqual(tasks_by_id(self.repo)["B"]["status"], "APPROVED")


if __name__ == "__main__":
    unittest.main()


class VerifyScopeTest(RepoCase):
    def test_out_of_scope_tracked_file_modified_by_verify_is_discarded(self):
        self.commit_file("README", "original\n")
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"],
                                 "verify_cmds": ["echo changed > README"]}])
        run_swarm(self.repo, "run", "--skip-review", plan={"A": {"write": {"src/a.py": "A\n"}}})
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED")
        changed = git(self.repo, "diff", "--name-only", "main", "agent/a").split()
        self.assertEqual(changed, ["src/a.py"])
        from tests.helpers import worktree_paths, events
        wt = [p for p in worktree_paths(self.repo) if p.name == "a"][0]
        self.assertEqual(git(wt, "status", "--porcelain"), "")
        disc = [e for e in events(self.repo) if e["event"] == "VERIFY_ARTIFACTS_DISCARDED"]
        self.assertEqual(disc[-1]["paths"], ["README"])

    def test_paths_with_spaces_and_unicode(self):
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/my file.py", "src/ü.py"],
                                 "verify_cmds": ["true"]}])
        plan = {"A": {"write": {"src/my file.py": "x\n", "src/ü.py": "y\n"}}}
        run_swarm(self.repo, "run", "--skip-review", plan=plan)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED")
        files = git(self.repo, "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "agent/a").splitlines()
        self.assertIn("src/my file.py", files)
        self.assertIn("src/ü.py", files)


class WorktreeRootTest(unittest.TestCase):
    def test_worktree_root_env_override(self):
        from unittest import mock
        from nim_swarm import common
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"SWARM_WORKTREE_ROOT": f"{d}/wt"}):
            self.assertEqual(common.worktree_root(), Path(f"{d}/wt"))
            self.assertTrue(gitops.worktree_path_for(Path("/x/repo"), "a").is_relative_to(Path(f"{d}/wt")))

    def test_worktree_root_default_under_cache(self):
        from unittest import mock
        from nim_swarm import common
        with tempfile.TemporaryDirectory() as d:
            env = {"HOME": d}
            with mock.patch.dict("os.environ", env):
                os_env = __import__("os").environ
                os_env.pop("SWARM_WORKTREE_ROOT", None)
                os_env.pop("XDG_CACHE_HOME", None)
                root = common.worktree_root()
            self.assertEqual(root, Path(d) / ".cache" / "nim-swarm" / "wt")
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)


class CrashRecoveryTest(RepoCase):
    def test_crash_recovery_refunds_attempt(self):
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"],
                                 "status": "RUNNING", "attempts": 1}])
        run_swarm(self.repo, "run", "--once", "--skip-review", plan={"A": {"write": {"src/a.py": "A\n"}}})
        rows = [m for m in metrics(self.repo) if m["task_id"] == "A"]
        self.assertEqual(rows[-1]["attempt"], 1)
        self.assertEqual(tasks_by_id(self.repo)["A"]["status"], "APPROVED")


class InternalErrorTest(RepoCase):
    def test_internal_error_does_not_kill_run(self):
        from unittest import mock
        write_tasks(self.repo, [
            {"id": "D", "title": "d", "write_scope": ["src/d.py"], "verify_cmds": ["true"]},
            {"id": "E", "title": "e", "write_scope": ["src/e.py"], "verify_cmds": ["true"]},
        ])
        top = Path(git(self.repo, "rev-parse", "--show-toplevel"))
        with mock.patch.dict("os.environ", {"SWARM_WORKTREE_ROOT": str(self.tmp / "wt")}):
            blocker = gitops.worktree_path_for(top, "e")
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_text("not a directory\n")
        plan = {"D": {"write": {"src/d.py": "D\n"}}, "E": {"write": {"src/e.py": "E\n"}}}
        res = run_swarm(self.repo, "run", "--skip-review", plan=plan)
        run_swarm(self.repo, "run", "--skip-review", plan=plan)
        tasks = tasks_by_id(self.repo)
        out = res.stdout + res.stderr
        self.assertEqual(tasks["D"]["status"], "APPROVED", out)
        self.assertEqual(tasks["E"]["status"], "NEEDS_HUMAN", out)
        self.assertEqual(int(tasks["E"].get("attempts") or 0), 0)
        self.assertIn("internal error", tasks["E"]["last_feedback"])
        self.assertNotIn("RUNNING", [t["status"] for t in tasks.values()])


class StopTest(RepoCase):
    def test_sigterm_kills_agents_and_resets_tasks(self):
        import os
        import signal
        import subprocess
        import time
        from tests.helpers import swarm_cmd, swarm_env
        write_tasks(self.repo, [{"id": "S", "title": "s", "write_scope": ["src/s.py"], "verify_cmds": ["true"]}])
        piddir = self.tmp / "pids"
        env = swarm_env(self.repo, plan={"S": {"sleep": 30, "write": {"src/s.py": "S\n"}}})
        env["FAKE_OC_PIDDIR"] = str(piddir)
        proc = subprocess.Popen(swarm_cmd("run", "--skip-review"), cwd=str(self.repo), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        pidfile = piddir / "S.pid"
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), "stub never started")
        agent_pid = int(pidfile.read_text())
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=15)
        deadline = time.monotonic() + 8
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(agent_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.1)
        self.assertFalse(alive, "agent process survived SIGTERM of the run")
        self.assertEqual(proc.returncode, 143, out)
        s = tasks_by_id(self.repo)["S"]
        self.assertEqual(s["status"], "CHANGES_REQUIRED", out)
        self.assertEqual(int(s.get("attempts") or 0), 0)
        self.assertEqual(s["last_feedback"], "stopped by user")


class SchedulerTest(RepoCase):
    def test_free_lane_picks_up_next_task(self):
        from tests.helpers import events
        write_tasks(self.repo, [
            {"id": f"T{i}", "title": f"t{i}", "write_scope": [f"src/t{i}.py"], "verify_cmds": ["true"]}
            for i in (1, 2, 3)
        ])
        plan = {"T1": {"sleep": 4, "write": {"src/t1.py": "1\n"}},
                "T2": {"write": {"src/t2.py": "2\n"}}, "T3": {"write": {"src/t3.py": "3\n"}}}
        res = run_swarm(self.repo, "run", "--skip-review", plan=plan)
        evs = events(self.repo)
        order = [(e["event"], e.get("task_id")) for e in evs]
        out = res.stdout + res.stderr
        self.assertIn(("TASK_FINISHED", "T1"), order, out)
        self.assertLess(order.index(("TASK_STARTED", "T3")), order.index(("TASK_FINISHED", "T1")), order)
        started = {e["task_id"]: e["worker"] for e in evs if e["event"] == "TASK_STARTED"}
        self.assertEqual(started["T3"], started["T2"])
        self.assertNotEqual(started["T1"], started["T2"])
        self.assertEqual({t["status"] for t in tasks_by_id(self.repo).values()}, {"APPROVED"})


class TamperTest(RepoCase):
    def test_agent_writing_main_repo_is_flagged(self):
        from tests.helpers import events
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}])
        plan = {"A": {"write": {"src/a.py": "A\n"}, "write_abs": {str(self.repo / "evil.txt"): "pwned\n"}}}
        res = run_swarm(self.repo, "run", "--skip-review", plan=plan)
        a = tasks_by_id(self.repo)["A"]
        self.assertEqual(a["status"], "NEEDS_HUMAN", res.stdout + res.stderr)
        self.assertIn("main repository changed during this attempt", a["last_feedback"])
        self.assertIn("evil.txt", a["last_feedback"])
        ev = [e for e in events(self.repo) if e["event"] == "MAIN_REPO_MODIFIED"]
        self.assertEqual(ev[-1]["task_id"], "A")
        self.assertIn("evil.txt", " ".join(ev[-1]["paths"]))

    def test_edit_to_already_dirty_file_is_flagged(self):
        self.commit_file("notes.txt", "original\n")
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}])
        (self.repo / "notes.txt").write_text("my uncommitted edit\n")
        plan = {"A": {"write": {"src/a.py": "A\n"}, "write_abs": {str(self.repo / "notes.txt"): "agent was here\n"}}}
        res = run_swarm(self.repo, "run", "--skip-review", plan=plan)
        a = tasks_by_id(self.repo)["A"]
        self.assertEqual(a["status"], "NEEDS_HUMAN", res.stdout + res.stderr)
        self.assertIn("notes.txt", a["last_feedback"])

    def test_fingerprint_ignores_state_write_temp_files(self):
        # tasks.yaml is saved via .tasks.yaml.<rand>.tmp; the other lane's save must not look like tampering.
        before = gitops.main_repo_fingerprint(self.repo)
        (self.repo / ".tasks.yaml.ab12cd.tmp").write_text("partial\n")
        self.assertEqual(gitops.fingerprint_changes(before, gitops.main_repo_fingerprint(self.repo)), [])

    def test_clean_attempt_not_flagged(self):
        from tests.helpers import events
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]},
                                {"id": "B", "title": "b", "write_scope": ["src/b.py"], "verify_cmds": ["true"]}])
        plan = {"A": {"write": {"src/a.py": "A\n"}}, "B": {"write": {"src/b.py": "B\n"}, "sleep": 1}}
        run_swarm(self.repo, "run", "--skip-review", plan=plan)
        self.assertEqual({t["status"] for t in tasks_by_id(self.repo).values()}, {"APPROVED"})
        self.assertNotIn("MAIN_REPO_MODIFIED", [e["event"] for e in events(self.repo)])

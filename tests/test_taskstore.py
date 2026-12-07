import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.helpers import (
    ROOT,
    cleanup_worktrees,
    make_repo,
    run_swarm,
    swarm_cmd,
    swarm_env,
    tasks_by_id,
    write_tasks,
)

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.tasks import TaskStore  # noqa: E402


def set_status(repo, tid, status):
    import yaml
    p = repo / "tasks.yaml"
    doc = yaml.safe_load(p.read_text())
    for t in doc["tasks"]:
        if t["id"] == tid:
            t["status"] = status
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


def bump(field):
    def fn(doc):
        t = doc["tasks"][0]
        t[field] = int(t.get(field) or 0) + 1
    return fn


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        write_tasks(self.repo, [
            {"id": "X", "title": "x", "write_scope": ["src/x.py"], "verify_cmds": ["true"]},
            {"id": "Y", "title": "y", "write_scope": ["src/y.py"], "verify_cmds": ["true"], "risk": "high"},
        ])

    def tearDown(self):
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()


class TaskStoreTest(StoreCase):
    def test_get_and_update_return_copies(self):
        store = TaskStore(self.repo)
        t = store.get("X")
        t["status"] = "FAILED"
        self.assertEqual(store.get("X")["status"], "READY")
        out = store.update("X", status="NEEDS_HUMAN")
        self.assertEqual(out["status"], "NEEDS_HUMAN")
        self.assertEqual(tasks_by_id(self.repo)["X"]["status"], "NEEDS_HUMAN")

    def test_concurrent_thread_updates_not_lost(self):
        store = TaskStore(self.repo)
        threads = [threading.Thread(target=lambda f=f: [store.update_doc(bump(f)) for _ in range(200)])
                   for f in ("ca", "cb")]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        x = tasks_by_id(self.repo)["X"]
        self.assertEqual((x["ca"], x["cb"]), (200, 200))

    def test_cross_process_update_not_lost(self):
        script = (
            "import sys; sys.path.insert(0, sys.argv[2]);"
            "from pathlib import Path; from nim_swarm.tasks import TaskStore;"
            "s = TaskStore(Path(sys.argv[1]));"
            "[s.update_doc(lambda d: d['tasks'][0].__setitem__('cb', int(d['tasks'][0].get('cb') or 0) + 1)) for _ in range(100)]"
        )
        child = subprocess.Popen([sys.executable, "-c", script, str(self.repo), str(ROOT / "src")])
        store = TaskStore(self.repo)
        for _ in range(100):
            store.update_doc(bump("ca"))
        self.assertEqual(child.wait(timeout=60), 0)
        x = tasks_by_id(self.repo)["X"]
        self.assertEqual((x["ca"], x["cb"]), (100, 100))


class ApproveDuringRunTest(StoreCase):
    def test_approve_during_run_not_lost(self):
        plan = {"Y": {"write": {"src/y.py": "Y\n"}}, "X": {"write": {"src/x.py": "X\n"}, "sleep": 3}}
        # First run only Y: park X as NEEDS_HUMAN, then make it READY again
        set_status(self.repo, "X", "NEEDS_HUMAN")
        res = run_swarm(self.repo, "run", "--once", "--skip-review", plan=plan)
        set_status(self.repo, "X", "READY")
        self.assertEqual(tasks_by_id(self.repo)["Y"]["status"], "AWAITING_APPROVAL", res.stdout + res.stderr)
        proc = subprocess.Popen(swarm_cmd("run", "--skip-review"), cwd=str(self.repo), env=swarm_env(self.repo),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(100):
            if tasks_by_id(self.repo)["X"].get("status") == "RUNNING":
                break
            time.sleep(0.05)
        self.assertEqual(run_swarm(self.repo, "approve", "Y").returncode, 0)
        out, _ = proc.communicate(timeout=60)
        tasks = tasks_by_id(self.repo)
        self.assertEqual(tasks["Y"]["status"], "APPROVED", out)
        self.assertEqual(tasks["X"]["status"], "APPROVED", out)


if __name__ == "__main__":
    unittest.main()

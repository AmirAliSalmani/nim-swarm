import http.client
import json
import re
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import cleanup_worktrees, make_repo, swarm_cmd, swarm_env, write_tasks


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DashboardCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        write_tasks(self.repo, [{"id": "A", "title": "a", "write_scope": ["src/a.py"], "verify_cmds": ["true"]}])
        self.port = free_port()
        self.proc = subprocess.Popen(
            swarm_cmd("ui", "--port", str(self.port), "--no-open"),
            cwd=str(self.repo), env=swarm_env(self.repo), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.host = f"127.0.0.1:{self.port}"
        for _ in range(100):
            try:
                status, body = self.request("GET", "/")
                if status == 200:
                    break
            except OSError:
                time.sleep(0.05)
        m = re.search(r'name="swarm-token" content="([^"]+)"', body)
        self.token = m.group(1) if m else ""

    def tearDown(self):
        try:
            self.request("POST", "/api/action", {"action": "stop_job"}, token=self.token)
        except OSError:
            pass
        self.proc.terminate()
        self.proc.wait(timeout=5)
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def request(self, method, path, body=None, token=None, host=None, ctype="application/json", raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": host or self.host}
        if token:
            headers["X-Swarm-Token"] = token
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = ctype
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace")
        conn.close()
        return resp.status, text

    def control(self):
        p = self.repo / ".swarm" / "control.json"
        return json.loads(p.read_text()) if p.exists() else None


class SecurityTest(DashboardCase):
    def test_token_is_served(self):
        self.assertTrue(len(self.token) >= 32)

    def test_post_without_token_forbidden(self):
        status, _ = self.request("POST", "/api/action", {"action": "pause"})
        self.assertEqual(status, 403)
        self.assertIsNone(self.control())

    def test_text_plain_post_rejected(self):
        status, _ = self.request("POST", "/api/action", {"action": "pause"}, token=self.token, ctype="text/plain")
        self.assertEqual(status, 415)
        self.assertIsNone(self.control())

    def test_foreign_host_forbidden(self):
        status, _ = self.request("GET", "/api/state", token=self.token, host=f"evil.example:{self.port}")
        self.assertEqual(status, 403)
        status, _ = self.request("GET", "/", host=f"evil.example:{self.port}")
        self.assertEqual(status, 403)

    def test_state_requires_token(self):
        status, _ = self.request("GET", "/api/state")
        self.assertEqual(status, 403)

    def test_valid_pause_accepted(self):
        status, _ = self.request("POST", "/api/action", {"action": "pause"}, token=self.token)
        self.assertEqual(status, 200)
        self.assertTrue(self.control()["paused"])


class RobustnessTest(DashboardCase):
    def test_malformed_json_400(self):
        status, text = self.request("POST", "/api/action", token=self.token, raw=b"{not json")
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(text))

    def test_pair_returns_immediately(self):
        t0 = time.monotonic()
        status, text = self.request("POST", "/api/action", {"action": "pair"}, token=self.token)
        self.assertEqual(status, 200)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertTrue(json.loads(text)["output"].startswith("Started"), text)

    def test_state_with_broken_tasks_yaml(self):
        (self.repo / "tasks.yaml").write_text("tasks: [\n")
        status, text = self.request("GET", "/api/state", token=self.token)
        self.assertEqual(status, 200)
        d = json.loads(text)
        self.assertEqual(d["tasks"], [])
        self.assertTrue(d["error"])


class RemoteHostTest(unittest.TestCase):
    def test_remote_host_requires_flag(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(Path(d))
            res = subprocess.run(swarm_cmd("ui", "--host", "0.0.0.0", "--port", str(free_port()), "--no-open"),
                                 cwd=str(repo), env=swarm_env(repo), capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("--allow-remote", res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()


class RenderingTest(unittest.TestCase):
    HTML = Path(__file__).resolve().parent.parent / "src" / "nim_swarm" / "dashboard" / "index.html"

    def test_index_has_no_inline_handlers(self):
        self.assertFalse("onclick=" in self.HTML.read_text(), "inline onclick handlers remain")

    @unittest.skipUnless(__import__("shutil").which("node"), "node not installed")
    def test_esc_escapes_quotes(self):
        html = self.HTML.read_text()
        m = re.search(r"function esc\(s\)\{.*?\}\n", html)
        self.assertIsNotNone(m)
        js = m.group(0) + "process.stdout.write(esc(`<a href=\"x\" onclick='y'>&`));"
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=10).stdout
        for ch in "<\"'":
            self.assertNotIn(ch, out)
        self.assertIn("&amp;", out)

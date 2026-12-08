import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import ROOT

SCRIPTS = [ROOT / "bin" / "swarm", ROOT / "bin" / "cswarm", ROOT / "install.sh", ROOT / "uninstall.sh"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CswarmTest(unittest.TestCase):
    def test_cswarm_does_not_force_subagent_model(self):
        text = (ROOT / "bin" / "cswarm").read_text()
        self.assertNotIn("CLAUDE_CODE_SUBAGENT_MODEL", text)

    def test_master_key_not_in_curl_argv(self):
        text = (ROOT / "bin" / "cswarm").read_text()
        self.assertNotIn("x-api-key: ${", text)
        self.assertNotIn("Bearer ${", text)


class ScriptHygieneTest(unittest.TestCase):
    def test_scripts_parse(self):
        for script in SCRIPTS:
            if script.exists():
                with self.subTest(script=script.name):
                    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
                    self.assertEqual(res.returncode, 0, res.stderr)

    def test_package_data_is_tracked(self):
        # A file that exists locally but is gitignored passes every local test and breaks every clone.
        pkg = ROOT / "src" / "nim_swarm"
        on_disk = sorted(str(p.relative_to(ROOT)) for p in pkg.rglob("*")
                         if p.is_file() and "__pycache__" not in p.parts)
        res = subprocess.run(["git", "ls-files", "src/nim_swarm"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(sorted(set(on_disk) - set(res.stdout.split())), [])

    def test_no_hardcoded_home_paths(self):
        res = subprocess.run(["git", "grep", "-n", "/" + "home/", "--", ".", ":!docs"], cwd=ROOT,
                             capture_output=True, text=True)
        self.assertEqual(res.stdout, "")


class StopProxyTest(unittest.TestCase):
    def test_stop_proxy_ignores_foreign_pid(self):
        with tempfile.TemporaryDirectory() as d:
            port = free_port()
            conf = Path(d) / ".config" / "nim-swarm"
            conf.mkdir(parents=True)
            victim = subprocess.Popen(["sleep", "60"])
            try:
                (conf / f"proxy_{port}.pid").write_text(f"{victim.pid}\n")
                env = dict(os.environ, HOME=d, SWARM_PROXY_PORT=str(port))
                res = subprocess.run(["bash", str(ROOT / "bin" / "swarm"), "proxy-stop"], env=env,
                                     capture_output=True, text=True, timeout=20)
                time.sleep(0.2)
                self.assertIsNone(victim.poll(), "proxy-stop killed a non-LiteLLM process")
                self.assertIn(f"PID {victim.pid} is not a LiteLLM process; removing stale PID file", res.stdout + res.stderr)
                self.assertFalse((conf / f"proxy_{port}.pid").exists())
            finally:
                victim.kill()
                victim.wait()


if __name__ == "__main__":
    unittest.main()

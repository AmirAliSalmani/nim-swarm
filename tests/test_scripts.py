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


FAKE_CURL = r"""#!/usr/bin/env bash
# Fake curl: health checks succeed; /v1/messages returns a 2 KB body, honouring -o and -w.
out=""; fmt=""; data=""; url=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w) fmt="$2"; shift 2 ;;
    -d) data="$2"; shift 2 ;;
    -H|--noproxy) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
[[ "$url" == */health/* ]] && exit 0
printf '%s\n' "$data" >> "$FAKE_CURL_LOG"
body=$(head -c 2000 /dev/zero | tr '\0' 'x')
if [[ -n "$out" ]]; then printf '%s' "$body" > "$out"; else printf '%s' "$body" || exit 23; fi
printf "${fmt//%\{http_code\}/200}"
"""


class SmokeTest(unittest.TestCase):
    def _run_smoke(self):
        d = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", d])
        conf = Path(d) / ".config" / "nim-swarm"
        conf.mkdir(parents=True)
        (conf / "keys.env").write_text("LITELLM_MASTER_KEY=sk-test\n")
        fakebin = Path(d) / "bin"
        fakebin.mkdir()
        (fakebin / "curl").write_text(FAKE_CURL)
        (fakebin / "curl").chmod(0o755)
        log = Path(d) / "curl.log"
        env = dict(os.environ, HOME=d, PATH=f"{fakebin}:{os.environ['PATH']}", FAKE_CURL_LOG=str(log),
                   SWARM_PROXY_PORT=str(free_port()))
        res = subprocess.run(["bash", str(ROOT / "bin" / "cswarm"), "--smoke"], env=env,
                             capture_output=True, text=True, timeout=30)
        return res, log.read_text()

    def test_smoke_reports_status_for_both_calls(self):
        res, _ = self._run_smoke()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((res.stdout).count("HTTP_STATUS:200"), 2, res.stdout)
        self.assertNotIn("Failed writing body", res.stderr)

    def test_smoke_leaves_room_for_thinking_models(self):
        _, log = self._run_smoke()
        bodies = [__import__("json").loads(line) for line in log.splitlines()]
        self.assertEqual(len(bodies), 2)
        for b in bodies:
            self.assertGreaterEqual(b["max_tokens"], 256)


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

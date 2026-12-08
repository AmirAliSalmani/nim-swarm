import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT


class InstallCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        self.stubs = Path(self._tmp.name) / "stubs"
        self.stubs.mkdir()
        for name in ("litellm", "opencode"):
            p = self.stubs / name
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, with_stubs=True, port=None):
        path = os.environ["PATH"]
        if with_stubs:
            path = f"{self.stubs}:{path}"
        else:
            # Drop any real litellm/opencode from PATH too.
            path = ":".join(p for p in path.split(":")
                            if not (Path(p, "litellm").exists() or Path(p, "opencode").exists()))
        env = dict(os.environ, HOME=str(self.home), PATH=path)
        env.pop("XDG_CONFIG_HOME", None)
        if port:
            env["SWARM_PROXY_PORT"] = str(port)
        return env

    def run_script(self, name, *args, **kw):
        return subprocess.run(["bash", str(ROOT / name), *args], env=self.env(**kw),
                              capture_output=True, text=True, timeout=60)

    @property
    def conf(self):
        return self.home / ".config" / "nim-swarm"


class InstallTest(InstallCase):
    def test_install_creates_files(self):
        res = self.run_script("install.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for rel in (".local/bin/swarm", ".local/bin/sw", ".local/bin/cswarm", ".local/bin/cs",
                    ".local/share/nim-swarm/nim_swarm/__main__.py", ".config/nim-swarm/config.yaml",
                    ".config/nim-swarm/keys.env"):
            with self.subTest(rel=rel):
                self.assertTrue((self.home / rel).exists())
        self.assertEqual((self.conf / "keys.env").stat().st_mode & 0o777, 0o600)

    def test_reinstall_preserves_edited_config(self):
        self.run_script("install.sh")
        cfg = self.conf / "config.yaml"
        cfg.write_text(cfg.read_text() + "# my edit\n")
        edited = cfg.read_text()
        res = self.run_script("install.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(cfg.read_text(), edited)
        self.assertTrue((self.conf / "config.yaml.new").exists())
        self.assertIn("config.yaml.new", res.stdout + res.stderr)

    def test_install_fails_without_litellm(self):
        res = self.run_script("install.sh", with_stubs=False)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("litellm", res.stdout + res.stderr)
        self.assertFalse((self.home / ".local" / "bin" / "swarm").exists())

    def test_dev_mode_symlinks_package(self):
        res = self.run_script("install.sh", "--dev")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        pkg = self.home / ".local/share/nim-swarm/nim_swarm"
        self.assertTrue(pkg.is_symlink())
        self.assertEqual(pkg.resolve(), (ROOT / "src" / "nim_swarm").resolve())

    def test_systemd_render_has_no_placeholders(self):
        res = self.run_script("install.sh", "--with-systemd", port=4321)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        unit = (self.home / ".config/systemd/user/nim-swarm-proxy.service").read_text()
        self.assertNotIn("__", unit)
        self.assertIn(f"ExecStart={self.stubs / 'litellm'} ", unit)
        self.assertIn("--port 4321", unit)
        self.assertIn("systemctl --user enable --now nim-swarm-proxy", res.stdout)

    def test_uninstall_keeps_keys(self):
        self.run_script("install.sh", "--with-systemd")
        (self.conf / "keys.env").write_text("NVIDIA_PRIMARY_KEY=x\n")
        res = self.run_script("uninstall.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((self.conf / "keys.env").exists())
        self.assertTrue((self.conf / "config.yaml").exists())
        for rel in (".local/bin/swarm", ".local/bin/sw", ".local/bin/cs", ".local/bin/cswarm",
                    ".local/share/nim-swarm", ".config/systemd/user/nim-swarm-proxy.service",
                    ".claude/skills/nim-swarm"):
            with self.subTest(rel=rel):
                self.assertFalse((self.home / rel).exists())


if __name__ == "__main__":
    unittest.main()

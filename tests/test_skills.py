import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.skills import load_task_skills, scan_skills  # noqa: E402


def make_skill(root: Path, name: str, deps=(), body="Do the thing.\n"):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    dep_line = f"dependencies: [{', '.join(deps)}]\n" if deps else ""
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} skill\n{dep_line}---\n{body}")
    return d


class SkillScanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "skills"
        self.root.mkdir()
        self.env = mock.patch.dict(os.environ, {"SWARM_SKILLS_DIRS": str(self.root)})
        self.env.start()
        os.environ.pop("SWARM_EXTRA_SKILLS_DIR", None)

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_symlink_loop_terminates(self):
        d = make_skill(self.root, "a")
        (d / "sub").mkdir()
        os.symlink(self.root, d / "sub" / "loop")
        t0 = time.monotonic()
        cat = scan_skills()
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(cat["count"], 1)
        self.assertEqual(cat["duplicates"], [])

    def test_resource_change_changes_hash(self):
        d = make_skill(self.root, "a")
        (d / "ref.md").write_text("v1\n")
        h1 = scan_skills()["skills"]["a"]["version_hash"]
        (d / "ref.md").write_text("v2\n")
        h2 = scan_skills()["skills"]["a"]["version_hash"]
        self.assertNotEqual(h1, h2)

    def test_cap_warning_includes_dependencies(self):
        make_skill(self.root, "a", deps=("b", "c", "d"))
        for n in ("b", "c", "d"):
            make_skill(self.root, n)
        cat = scan_skills()
        with tempfile.TemporaryDirectory() as repo:
            (Path(repo) / ".swarm").mkdir()
            _, loaded, warnings = load_task_skills(Path(repo), {"id": "T", "skills": ["a"]}, cat)
        self.assertEqual([s["name"] for s in loaded], ["a", "b", "c"])
        self.assertTrue(any("d" in w and "Capped" in w for w in warnings), warnings)


if __name__ == "__main__":
    unittest.main()

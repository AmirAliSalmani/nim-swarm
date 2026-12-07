import sys
import unittest

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.tasks import validate_tasks_doc  # noqa: E402


def t(tid, scope, **kw):
    d = {"id": tid, "title": tid, "write_scope": scope, "verify_cmds": ["true"], "acceptance_criteria": ["x"]}
    d.update(kw)
    return d


class ValidateTest(unittest.TestCase):
    def test_validate_ignores_integrated_tasks_for_collisions(self):
        doc = {"tasks": [t("A", ["src/a.py"], status="INTEGRATED"), t("B", ["src/a.py"])]}
        self.assertEqual(validate_tasks_doc(doc), [])

    def test_validate_flags_parallel_collision(self):
        doc = {"tasks": [t("A", ["src/*.py"]), t("B", ["src/a.py"])]}
        self.assertTrue(any("collision" in e for e in validate_tasks_doc(doc)))


if __name__ == "__main__":
    unittest.main()

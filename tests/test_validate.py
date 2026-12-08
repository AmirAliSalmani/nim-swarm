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


class TaskIdTest(unittest.TestCase):
    def errors_for(self, *ids):
        return validate_tasks_doc({"tasks": [t(i, [f"src/{n}.py"]) for n, i in enumerate(ids)]})

    def test_valid_ids(self):
        self.assertEqual(self.errors_for("A-1", "task_2.v3"), [])

    def test_invalid_ids(self):
        for bad in ["x'y", "a b", "<b>", "", "a" * 65, "-lead"]:
            with self.subTest(bad=bad):
                errs = self.errors_for(bad)
                self.assertTrue(any("invalid id" in e for e in errs), errs)

    def test_case_insensitive_duplicate(self):
        errs = self.errors_for("Api-1", "api-1")
        self.assertTrue(any("case-insensitive duplicate" in e for e in errs), errs)

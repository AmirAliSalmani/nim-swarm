import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT, cleanup_worktrees, make_repo, run_swarm, start_fake_litellm, tasks_by_id, write_tasks

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.review import clip  # noqa: E402


class ClipTest(unittest.TestCase):
    def test_clip_marks_truncation(self):
        out, cut = clip("abcdefghij", 4, "the diff")
        self.assertTrue(cut)
        self.assertTrue(out.startswith("abcd"))
        self.assertIn("[TRUNCATED: showing 4 of 10 chars of the diff]", out)
        out, cut = clip("abc", 4, "x")
        self.assertEqual((out, cut), ("abc", False))

    def test_clip_tail_keeps_end(self):
        out, cut = clip("0123456789", 3, "CI log", keep="tail")
        self.assertTrue(cut)
        self.assertIn("789", out)
        self.assertNotIn("0123", out)
        self.assertIn("[TRUNCATED: showing 3 of 10 chars of CI log]", out)


class ReviewLimitValidationTest(unittest.TestCase):
    def test_review_max_diff_chars_must_be_positive_int(self):
        from nim_swarm.tasks import validate_tasks_doc
        task = {"id": "V", "title": "v", "write_scope": ["a"], "verify_cmds": ["true"], "acceptance_criteria": ["x"]}
        for bad in (0, -5, "100", True):
            errs = validate_tasks_doc({"tasks": [task], "review_max_diff_chars": bad})
            self.assertTrue(any("review_max_diff_chars" in e for e in errs), bad)
        self.assertEqual(validate_tasks_doc({"tasks": [task], "review_max_diff_chars": 500}), [])


class ReviewGateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_repo(self.tmp)
        self.llm = None

    def tearDown(self):
        if self.llm:
            self.llm.stop()
        cleanup_worktrees(self.repo)
        self._tmp.cleanup()

    def run_one(self, content, script, **doc_fields):
        write_tasks(self.repo, [{"id": "V", "title": "v", "write_scope": ["src/v.py"], "verify_cmds": ["true"]}],
                    **doc_fields)
        self.llm = start_fake_litellm(self.tmp, script)
        res = run_swarm(self.repo, "run", env={"SWARM_PROXY_PORT": str(self.llm.port)},
                        plan={"V": {"write": {"src/v.py": content}}})
        return res, tasks_by_id(self.repo)["V"]

    def test_oversized_diff_needs_review_without_model_call(self):
        res, v = self.run_one("x = 1\n" * 200, ["{}"], review_max_diff_chars=100)
        out = res.stdout + res.stderr
        self.assertEqual(v["status"], "NEEDS_REVIEW", out)
        self.assertIn("diff exceeds review_max_diff_chars", v["last_feedback"])
        self.assertEqual(self.llm.requests(), [])

    def test_non_json_review_message(self):
        res, v = self.run_one("x = 1\n", ["Sure! Here is my review: looks good."])
        out = res.stdout + res.stderr
        self.assertEqual(v["status"], "NEEDS_REVIEW", out)
        self.assertIn("reviewer returned non-JSON content", v["last_feedback"])
        self.assertIn("Sure! Here is my review", v["last_feedback"])


if __name__ == "__main__":
    unittest.main()

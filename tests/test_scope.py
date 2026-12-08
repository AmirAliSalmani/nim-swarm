import sys
import unittest

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.scope import path_matches_pattern, scopes_overlap  # noqa: E402

MATCH = [
    ("src/foo/x.py", "src/*.py", False),
    ("src/x.py", "src/*.py", True),
    ("src/foo/x.py", "src/**/*.py", True),
    ("src/x.py", "src/**/*.py", True),
    ("src/x.py", "src", True),
    ("srcx/a", "src", False),
    ("docs/a/b.md", "**/*.md", True),
    ("src/foo/bar", "src/foo/**", True),
    ("src/foo", "src/foo/**", True),
    ("./src/x.py", "src/x.py", True),
]

OVERLAP = [
    (["src/*.py"], ["src/foo/**"], False),
    (["src/**"], ["src/foo/x.py"], True),
    (["src/*.py"], ["src/a.py"], True),
    (["src"], ["src/a.py"], True),
    (["src/a.py"], ["src/b.py"], False),
    (["**/*.md"], ["docs/x.md"], True),
    (["src/[ab].py"], ["src/c.py"], False),
    (["src/*.py"], ["src/*_test.py"], True),
    (["src/foo"], ["src/foobar.py"], False),
    (["tests/**"], ["src/**"], False),
]


class ScopeTest(unittest.TestCase):
    def test_path_matches_pattern_table(self):
        for path, pat, expected in MATCH:
            with self.subTest(path=path, pat=pat):
                self.assertEqual(path_matches_pattern(path, pat), expected)

    def test_scopes_overlap_table(self):
        for a, b, expected in OVERLAP:
            with self.subTest(a=a, b=b):
                self.assertEqual(bool(scopes_overlap(a, b)), expected)
                self.assertEqual(bool(scopes_overlap(b, a)), expected)


if __name__ == "__main__":
    unittest.main()

import unittest

from tests.helpers import ROOT


class CswarmTest(unittest.TestCase):
    def test_cswarm_does_not_force_subagent_model(self):
        text = (ROOT / "bin" / "cswarm").read_text()
        self.assertNotIn("CLAUDE_CODE_SUBAGENT_MODEL", text)


if __name__ == "__main__":
    unittest.main()

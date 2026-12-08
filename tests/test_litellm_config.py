import sys
import unittest

import yaml

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "src"))
from nim_swarm.agents import choose_model_for_attempt  # noqa: E402

CONFIG = yaml.safe_load((ROOT / "config" / "litellm.config.yaml").read_text())


def fallbacks():
    out = {}
    for entry in CONFIG["router_settings"]["fallbacks"]:
        out.update(entry)
    return out


def underlying(alias):
    return {d["litellm_params"]["model"] for d in CONFIG["model_list"] if d["model_name"] == alias}


class LiteLLMConfigTest(unittest.TestCase):
    def test_every_deployment_has_rpm_at_most_40(self):
        for d in CONFIG["model_list"]:
            with self.subTest(alias=d["model_name"], key=d["litellm_params"]["api_key"]):
                rpm = d["litellm_params"].get("rpm")
                self.assertIsInstance(rpm, int)
                self.assertLessEqual(rpm, 40)

    def test_no_fallback_to_same_underlying_model(self):
        for src, targets in fallbacks().items():
            for tgt in targets:
                with self.subTest(src=src, tgt=tgt):
                    self.assertTrue(underlying(tgt), f"unknown fallback alias {tgt}")
                    self.assertFalse(underlying(src) & underlying(tgt))

    def test_fallbacks_exact(self):
        self.assertEqual(fallbacks(), {
            "coder": ["coder-alt"], "coder-b": ["coder-alt"], "coder-alt": ["coder-b"],
            "reviewer": ["reviewer-backup"], "fast": ["fast-backup"],
        })

    def test_architect_has_no_fallback(self):
        self.assertNotIn("architect", fallbacks())
        self.assertNotIn("architect-b", fallbacks())

    def test_architect_b_prefers_secondary_key(self):
        deps = sorted((d["litellm_params"]["order"], d["litellm_params"]["api_key"])
                      for d in CONFIG["model_list"] if d["model_name"] == "architect-b")
        self.assertEqual(deps, [(1, "os.environ/NVIDIA_SECONDARY_KEY"), (2, "os.environ/NVIDIA_PRIMARY_KEY")])
        self.assertEqual(underlying("architect-b"), underlying("architect"))

    def test_rate_limit_retries_zero(self):
        self.assertEqual(CONFIG["router_settings"]["retry_policy"]["RateLimitErrorRetries"], 0)


class EscalationTest(unittest.TestCase):
    def test_escalation_is_lane_aware(self):
        cases = [
            # (task fields, lane, attempt) -> (model, escalated)
            (({}, "coder", 1), ("coder", False)),
            (({"preferred_model": "fast"}, "coder", 1), ("fast", False)),
            (({"assigned_model": "coder"}, "coder", 2), ("architect", True)),
            (({"assigned_model": "coder-b"}, "coder-b", 2), ("architect-b", True)),
            (({"assigned_model": "architect"}, "coder", 3), ("coder-alt", True)),
            (({"assigned_model": "architect-b"}, "coder-b", 3), ("coder-alt", True)),
            (({"assigned_model": "coder-alt"}, "coder-b", 4), ("coder-b", True)),
        ]
        for (task, lane, attempt), want in cases:
            with self.subTest(task=task, lane=lane, attempt=attempt):
                self.assertEqual(choose_model_for_attempt(task, lane, attempt), want)


if __name__ == "__main__":
    unittest.main()

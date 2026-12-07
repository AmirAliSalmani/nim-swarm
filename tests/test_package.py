import importlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT, SWARM_ENTRY, base_env

MODULES = {
    "common": ["utc_now", "clean_env", "atomic_write_text", "atomic_write_yaml", "append_jsonl", "emit_event",
               "read_control", "set_paused", "run_cmd", "check_proxy_health", "acquire_repo_lock"],
    "gitops": ["git_root", "git_head", "git_current_branch", "collect_modified_files", "worktree_path_for",
               "prepare_worktree", "remove_worktree", "commit_worktree_changes"],
    "scope": ["normalize_rel", "path_matches_pattern", "scopes_overlap", "check_write_scope"],
    "tasks": ["load_tasks_doc", "save_tasks_doc", "validate_tasks_doc"],
    "skills": ["skill_search_roots", "parse_frontmatter", "scan_skills", "save_skills_catalog", "load_task_skills"],
    "verify": ["run_verify_cmds", "capture_baseline"],
    "agents": ["parse_opencode_jsonl", "opencode_run_cmd", "choose_model_for_attempt", "throttle_aggregate_rpm"],
    "review": ["call_litellm_json", "run_independent_review"],
    "dispatch": ["execute_single_task", "cmd_run", "cmd_race"],
    "merge": ["cmd_merge"],
    "cli": ["write_vscode_tasks", "cmd_init", "cmd_skills", "cmd_validate", "cmd_status", "cmd_pause",
            "cmd_resume", "cmd_approve", "cmd_retry", "cmd_watch", "main"],
    "dashboard.server": ["cmd_ui", "compute_effectiveness"],
}


class PackageTest(unittest.TestCase):
    def test_all_v15_functions_importable(self):
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        try:
            for mod, names in MODULES.items():
                m = importlib.import_module(f"nim_swarm.{mod}")
                for n in names:
                    self.assertTrue(callable(getattr(m, n, None)), f"nim_swarm.{mod}.{n} missing")
        finally:
            sys.path.remove(str(ROOT / "src"))

    def test_cli_help_lists_all_commands(self):
        with tempfile.TemporaryDirectory() as d:
            res = subprocess.run([*SWARM_ENTRY, "--help"], text=True, capture_output=True, env=base_env(Path(d)))
        self.assertEqual(res.returncode, 0, res.stderr)
        for cmd in "init skills validate status watch pause resume approve retry ui run race merge".split():
            self.assertIn(cmd, res.stdout)

    def test_entry_is_package(self):
        self.assertIn("nim_swarm", " ".join(SWARM_ENTRY))


if __name__ == "__main__":
    unittest.main()

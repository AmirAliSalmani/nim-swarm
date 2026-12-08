"""nim_swarm.cli."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .agents import parse_opencode_jsonl
from .common import DECISIONS_FILE_NAME, HS_PROTO, H_PROTO, OPENCODE_CONFIG_NAME, SPEC_FILE_NAME, SWARM_DIR_NAME, TASKS_FILE_NAME, atomic_write_text, atomic_write_yaml, check_proxy_health, emit_event, read_control, set_paused, utc_now
from .gitops import git_current_branch, git_root, task_has_live_commit
from .skills import save_skills_catalog, scan_skills
from .tasks import TaskStore, load_tasks_doc, validate_tasks_doc


def write_vscode_tasks(repo: Path, force: bool = False) -> None:
    vs_path = repo / ".vscode" / "tasks.json"
    if vs_path.exists() and not force:
        return
    tasks_cfg = {
        "version": "2.0.0",
        "tasks": [
            {"label": "Swarm: Open Project Control Center (:4099)", "type": "shell", "command": "sw ui", "isBackground": True, "problemMatcher": [], "presentation": {"reveal": "always", "panel": "dedicated"}, "group": {"kind": "build", "isDefault": True}},
            {"label": "Swarm: Interactive Menu", "type": "shell", "command": "sw", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "dedicated"}},
            {"label": "Swarm: Run Parallel Workers (2x)", "type": "shell", "command": "sw run --max-workers 2", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "dedicated"}},
            {"label": "Swarm: Watch Live Workers", "type": "shell", "command": "sw watch", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "dedicated"}},
            {"label": "Swarm: Index & List Skills", "type": "shell", "command": "sw skills", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "shared"}},
            {"label": "Swarm: Open OpenCode Web UI (Pair Link)", "type": "shell", "command": "sw pair", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "dedicated"}},
            {"label": "Swarm: Validate tasks.yaml DAG", "type": "shell", "command": "sw validate", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "shared"}},
            {"label": "Swarm: Merge Approved -> swarm/integration", "type": "shell", "command": "sw merge", "problemMatcher": [], "presentation": {"reveal": "always", "panel": "shared"}},
        ],
    }
    atomic_write_text(vs_path, json.dumps(tasks_cfg, indent=2) + "\n")


def cmd_init(args: argparse.Namespace) -> int:
    repo = git_root()
    port = int(os.environ.get("SWARM_PROXY_PORT", "4000"))

    gi = repo / ".gitignore"
    gi_text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    if ".swarm/" not in gi_text.splitlines():
        gi_text = (gi_text.rstrip() + "\n.swarm/\n").lstrip("\n")
        atomic_write_text(gi, gi_text)

    oc_path = repo / OPENCODE_CONFIG_NAME
    if not oc_path.exists() or args.force:
        oc_cfg = {
            "$schema": f"{HS_PROTO}opencode.ai/config.json",
            "provider": {
                "nim-proxy": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Local NIM LiteLLM Proxy",
                    "options": {
                        "baseURL": f"{H_PROTO}127.0.0.1:{port}/v1",
                        "apiKey": "{env:LITELLM_MASTER_KEY}",
                    },
                    "models": {
                        "architect": {"name": "Architect (Kimi K3.1 Pro)", "tool_call": True, "limit": {"context": 1000000, "output": 32768}},
                        "architect-b": {"name": "Architect B (Kimi K3.1 Pro, Acct B)", "tool_call": True, "limit": {"context": 1000000, "output": 32768}},
                        "coder": {"name": "Coder A (Inkling 2 Small, Acct A)", "tool_call": True, "limit": {"context": 1000000, "output": 32768}},
                        "coder-b": {"name": "Coder B (Inkling 2 Small, Acct B)", "tool_call": True, "limit": {"context": 1000000, "output": 32768}},
                        "coder-alt": {"name": "Coder Alt (MiniMax M3.1 Flash)", "tool_call": True, "limit": {"context": 1000000, "output": 32768}},
                        "reviewer": {"name": "Reviewer (Step 5 Preview)", "tool_call": True, "limit": {"context": 1000000, "output": 32768}},
                        "fast": {"name": "Fast (Nemotron 3.5 Super VL)", "tool_call": True, "limit": {"context": 262144, "output": 16384}},
                    },
                }
            },
        }
        atomic_write_text(oc_path, json.dumps(oc_cfg, indent=2) + "\n")

    write_vscode_tasks(repo, force=args.force)

    if not (repo / SPEC_FILE_NAME).exists():
        atomic_write_text(repo / SPEC_FILE_NAME, "# SPEC.md (Contract v1)\n\n## Overview\nDescribe architecture, frozen interfaces, schemas, and invariants here.\n")
    if not (repo / DECISIONS_FILE_NAME).exists():
        atomic_write_text(repo / DECISIONS_FILE_NAME, "# DECISIONS.md\n\nAppend-only log of approved architectural changes.\n")
    if not (repo / TASKS_FILE_NAME).exists():
        starter = {
            "contract_version": 1,
            "spec_status": "NORMAL",
            "baseline_cmds": [],
            "final_verify_cmds": [],
            "tasks": [
                {
                    "id": "TASK-001",
                    "title": "Example task (replace via architect or manual edit)",
                    "status": "READY",
                    "risk": "medium",
                    "depends_on": [],
                    "skills": [],
                    "write_scope": ["src/example.py", "tests/test_example.py"],
                    "acceptance_criteria": ["Implement example feature and unit test"],
                    "verify_cmds": ["python3 -m unittest discover -s tests"],
                    "max_attempts": 3,
                }
            ],
        }
        atomic_write_yaml(repo / TASKS_FILE_NAME, starter)

    catalog = scan_skills()
    save_skills_catalog(repo, catalog)
    emit_event(repo, "PROJECT_INITIALIZED", skills_indexed=catalog["count"])
    print(f"Initialized swarm v1.5 + .vscode/tasks.json in {repo} (proxy :{port}, {catalog['count']} skills indexed).")
    return 0


def cmd_skills(args: argparse.Namespace) -> int:
    try:
        repo: Path | None = git_root()
    except Exception:
        repo = None
    catalog = scan_skills()
    out = save_skills_catalog(repo, catalog)
    if args.json:
        print(json.dumps(catalog, indent=2))
        return 0
    print(f"Indexed {catalog['count']} skill(s) from: {', '.join(catalog['roots']) or '(none found)'}")
    print(f"Catalog saved to: {out}")
    if catalog["duplicates"]:
        print(f"Duplicates ignored ({len(catalog['duplicates'])}): {[d['name'] for d in catalog['duplicates'][:10]]}")
    print("-" * 86)
    shown = 0
    for name, info in catalog["skills"].items():
        if args.query and args.query.lower() not in (name + " " + info["description"]).lower():
            continue
        res_cnt = len(info.get("resources") or [])
        print(f"{name:30s} | {info['version_hash']} | res={res_cnt:<2d} | {info['description'][:72]}")
        shown += 1
        if not args.all and shown >= 40:
            rem = catalog["count"] - shown
            if rem > 0:
                print(f"... ({rem} more skills; pass --all or --query <term> to filter)")
            break
    return 0


def cmd_validate(_args: argparse.Namespace) -> int:
    repo = git_root()
    doc = load_tasks_doc(repo)
    catalog = scan_skills()
    save_skills_catalog(repo, catalog)
    errs = validate_tasks_doc(doc, catalog)
    if errs:
        print("VALIDATION FAILED:")
        for e in errs:
            print(f"  - {e}")
        return 1
    print(f"VALIDATION OK: {len(doc['tasks'])} tasks, DAG acyclic, scopes disjoint, skills valid ({catalog['count']} indexed).")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    repo = git_root()
    if not (repo / TASKS_FILE_NAME).exists():
        print("No tasks.yaml in this repository. Run 'sw init' first.")
        return 0
    doc = load_tasks_doc(repo)
    errs = validate_tasks_doc(doc)
    ctrl = read_control(repo)
    pause_tag = " [PAUSED]" if ctrl.get("paused") else ""
    print(f"Repo: {repo.name} | Branch: {git_current_branch(repo)} | Contract v{doc.get('contract_version', 1)} ({doc.get('spec_status', 'NORMAL')}){pause_tag}")
    if errs:
        print(f"WARNING: {len(errs)} DAG issue(s) — run 'sw validate'")
    print("-" * 92)
    print(f"{'ID':10s} {'STATUS':18s} {'RISK':6s} {'ATT':3s} {'MODEL':10s} {'SKILLS':16s} TITLE")
    print("-" * 92)
    for t in doc["tasks"]:
        sks = ",".join(t.get("skills") or [])[:15] or "-"
        print(
            f"{t['id']:10s} {t.get('status','READY'):18s} {str(t.get('risk','med'))[:6]:6s} "
            f"{str(t.get('attempts',0)):3s} {str(t.get('assigned_model','-'))[:10]:10s} {sks:16s} {t['title'][:28]}"
        )
    mp = repo / SWARM_DIR_NAME / "metrics.jsonl"
    if mp.exists():
        lines = [l for l in mp.read_text(encoding="utf-8").splitlines() if l.strip()]
        print(f"\nMetrics: {len(lines)} attempt(s) in .swarm/metrics.jsonl")
    return 0


def cmd_pause(_args: argparse.Namespace) -> int:
    repo = git_root()
    set_paused(repo, True)
    print("Swarm scheduling PAUSED (active workers finish current step; next wave waits).")
    return 0


def cmd_resume(_args: argparse.Namespace) -> int:
    repo = git_root()
    set_paused(repo, False)
    print("Swarm scheduling RESUMED.")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    repo = git_root()
    doc = load_tasks_doc(repo)
    matches = [t for t in doc["tasks"] if t["id"] == args.task_id]
    if not matches:
        print(f"ERROR: Task '{args.task_id}' not found.", file=sys.stderr)
        return 1
    t = matches[0]
    if t.get("status") not in ("AWAITING_APPROVAL", "NEEDS_REVIEW", "CHANGES_REQUIRED", "NEEDS_HUMAN"):
        print(f"Task {t['id']} is already '{t.get('status')}'.")
        return 0
    if not task_has_live_commit(repo, t):
        print(f"ERROR: Task {t['id']} has no verified commit on {t.get('branch') or '(no branch)'}; re-run it with 'sw retry {t['id']}'.", file=sys.stderr)
        return 1
    t = TaskStore(repo).update(t["id"], status="APPROVED", human_approved_at=utc_now())
    emit_event(repo, "TASK_APPROVED_BY_HUMAN", task_id=t["id"], commit=t["commit_hash"][:8])
    print(f"Approved {t['id']} ({t['commit_hash'][:8]}). Run 'sw merge' when ready.")
    return 0


RETRYABLE_STATUSES = frozenset({"CHANGES_REQUIRED", "NEEDS_HUMAN", "NEEDS_REVIEW", "FAILED"})


def cmd_retry(args: argparse.Namespace) -> int:
    repo = git_root()
    doc = load_tasks_doc(repo)
    matches = [t for t in doc["tasks"] if t["id"] == args.task_id]
    if not matches:
        print(f"ERROR: Task '{args.task_id}' not found.", file=sys.stderr)
        return 1
    t = matches[0]
    if t.get("status") not in RETRYABLE_STATUSES:
        print(f"ERROR: cannot retry task in status {t.get('status')} (allowed: {', '.join(sorted(RETRYABLE_STATUSES))}).",
              file=sys.stderr)
        return 1
    fields = {"status": "CHANGES_REQUIRED" if int(t.get("attempts") or 0) > 0 else "READY", "last_fail_sig": ""}
    if int(t.get("attempts") or 0) >= int(t.get("max_attempts") or 3):
        fields["max_attempts"] = int(t.get("attempts") or 0) + 1
    t = TaskStore(repo).update(t["id"], **fields)
    emit_event(repo, "TASK_RETRY_QUEUED", task_id=t["id"], max_attempts=t["max_attempts"])
    print(f"Re-queued {t['id']} (status={t['status']}, max_attempts={t['max_attempts']}).")
    return 0


def cmd_watch(_args: argparse.Namespace) -> int:
    repo = git_root()
    port = int(os.environ.get("SWARM_PROXY_PORT", "4000"))
    try:
        while True:
            sys.stdout.write("\033[2J\033[H")
            healthy = check_proxy_health(port)
            paused = read_control(repo).get("paused", False)
            print(f"=== SWARM LIVE WATCH | {repo.name} ({git_current_branch(repo)}) | Proxy :{port} {'ONLINE' if healthy else 'OFFLINE'}{' | PAUSED' if paused else ''} | Ctrl+C ===")
            if (repo / TASKS_FILE_NAME).exists():
                doc = load_tasks_doc(repo)
                for t in doc["tasks"]:
                    tid = t["id"]
                    st = t.get("status", "READY")
                    att = t.get("attempts", 0)
                    mdl = t.get("assigned_model", "-")
                    print(f"\n[{tid}] {st:18s} | model={mdl:10s} | att={att} | skills={t.get('skills',[])} | {t['title']}")
                    lp = repo / SWARM_DIR_NAME / f"{tid}_attempt{att}.jsonl"
                    if att and lp.exists():
                        parsed = parse_opencode_jsonl(lp)
                        print(f"    tokens: in={parsed['input_tokens']} out={parsed['output_tokens']} tools={parsed['tool_calls']} errs={parsed['tool_errors']}")
                        for ev in parsed["events"][-4:]:
                            print(f"    > {ev}")
            sys.stdout.flush()
            time.sleep(1.5)
    except KeyboardInterrupt:
        print("\nStopped live watch.")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="swarm", description="NIM Swarm v1.5 Multi-Agent Dispatcher")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--force", action="store_true")

    p_skills = sub.add_parser("skills")
    p_skills.add_argument("--query", "-q", default="")
    p_skills.add_argument("--all", action="store_true")
    p_skills.add_argument("--json", action="store_true")

    sub.add_parser("validate")
    sub.add_parser("status")
    sub.add_parser("watch")
    sub.add_parser("pause")
    sub.add_parser("resume")

    p_app = sub.add_parser("approve")
    p_app.add_argument("task_id")

    p_ret = sub.add_parser("retry")
    p_ret.add_argument("task_id")

    p_ui = sub.add_parser("ui")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=4099)
    p_ui.add_argument("--no-open", action="store_true")
    p_ui.add_argument("--allow-remote", action="store_true", help="allow binding to a non-loopback host")

    p_run = sub.add_parser("run")
    p_run.add_argument("--max-workers", type=int, default=2)
    p_run.add_argument("--once", action="store_true")
    p_run.add_argument("--skip-review", action="store_true")
    p_run.add_argument("--allow-failing-baseline", action="store_true",
                       help="dispatch even when baseline_cmds fail on the run base")

    p_race = sub.add_parser("race")
    p_race.add_argument("task_id")
    p_race.add_argument("--allow-failing-baseline", action="store_true")

    p_merge = sub.add_parser("merge")
    p_merge.add_argument("--target-branch", default="swarm/integration")
    p_merge.add_argument("--allow-degraded", action="store_true")
    p_merge.add_argument("--rebuild", action="store_true", help="recreate the integration branch from HEAD and re-merge all approved and integrated tasks")

    args = parser.parse_args()
    from .dashboard.server import cmd_ui
    from .dispatch import cmd_race, cmd_run
    from .merge import cmd_merge

    dispatch = {
        "init": cmd_init,
        "skills": cmd_skills,
        "validate": cmd_validate,
        "status": cmd_status,
        "watch": cmd_watch,
        "pause": cmd_pause,
        "resume": cmd_resume,
        "approve": cmd_approve,
        "retry": cmd_retry,
        "ui": cmd_ui,
        "run": cmd_run,
        "race": cmd_race,
        "merge": cmd_merge,
    }
    try:
        return dispatch[args.cmd](args)
    except Exception as exc:
        print(f"SWARM ERROR: {exc}", file=sys.stderr)
        if os.environ.get("SWARM_DEBUG") == "1":
            import traceback
            traceback.print_exc()
        return 1

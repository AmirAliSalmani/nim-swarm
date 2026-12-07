"""nim_swarm.merge."""

from __future__ import annotations

import argparse

from .common import acquire_repo_lock, emit_event, run_cmd
from .gitops import git_head, git_root, prepare_worktree, remove_worktree, worktree_path_for
from .tasks import load_tasks_doc, save_tasks_doc
from .verify import run_verify_cmds


def cmd_merge(args: argparse.Namespace) -> int:
    repo = git_root()
    lock = acquire_repo_lock(repo)
    try:
        doc = load_tasks_doc(repo)
        if doc.get("spec_status") == "DEGRADED" and not args.allow_degraded:
            print("BLOCKED: spec_status is DEGRADED. Re-run with --allow-degraded after manual spec review.")
            return 1
        awaiting = [t["id"] for t in doc["tasks"] if t.get("status") == "AWAITING_APPROVAL"]
        if awaiting:
            print(f"NOTE: High-risk task(s) awaiting human approval (not merged): {awaiting}. Use 'sw approve <ID>' first.")
        approved = [t for t in doc["tasks"] if t.get("status") == "APPROVED" and t.get("branch")]
        if not approved:
            print("No APPROVED tasks ready to merge.")
            return 0

        integ_branch = args.target_branch
        base_commit = git_head(repo)
        integ_wt = worktree_path_for(repo, "integration")
        prepare_worktree(repo, integ_wt, integ_branch, base_commit, reset=True)

        merged_ids = []
        for t in approved:
            br = t["branch"]
            res = run_cmd(
                ["git", "-c", "user.name=Swarm Integrator", "-c", "user.email=swarm@local", "merge", "--no-ff", br, "-m", f"Integrate {t['id']}: {t['title']}"],
                cwd=integ_wt, timeout=30,
            )
            if res.returncode != 0:
                run_cmd(["git", "merge", "--abort"], cwd=integ_wt, timeout=15)
                print(f"MERGE CONFLICT on {t['id']} ({br}): {res.stderr.strip()}")
                emit_event(repo, "MERGE_CONFLICT", task_id=t["id"], branch=br)
                remove_worktree(repo, integ_wt)
                return 1
            merged_ids.append(t["id"])

        all_cmds: list[str] = []
        for c in (doc.get("baseline_cmds") or []):
            if c not in all_cmds:
                all_cmds.append(c)
        for t in approved:
            for c in t.get("verify_cmds") or []:
                if c not in all_cmds:
                    all_cmds.append(c)
        for c in (doc.get("final_verify_cmds") or []):
            if c not in all_cmds:
                all_cmds.append(c)

        ok, ci_log, _ = run_verify_cmds(integ_wt, all_cmds, timeout=240)
        if not ok:
            print("INTEGRATION / FINAL ACCEPTANCE FAILED:\n" + ci_log[-2000:])
            emit_event(repo, "FINAL_ACCEPTANCE_FAILED", tasks=merged_ids)
            remove_worktree(repo, integ_wt)
            return 1

        integ_head = git_head(integ_wt)
        remove_worktree(repo, integ_wt)
        for t in approved:
            t["status"] = "INTEGRATED"
            t["integrated_commit"] = integ_head
            remove_worktree(repo, worktree_path_for(repo, t["id"].lower()))
        save_tasks_doc(repo, doc)
        emit_event(repo, "MERGE_COMPLETED", tasks=merged_ids, branch=integ_branch, commit=integ_head[:8])

        remaining = [t["id"] for t in doc["tasks"] if t.get("status") != "INTEGRATED"]
        if not remaining:
            emit_event(repo, "PROJECT_COMPLETED", branch=integ_branch, commit=integ_head[:8])
        print(f"INTEGRATED {merged_ids} into '{integ_branch}' at {integ_head[:8]} (all {len(all_cmds)} verification check(s) passed). Main untouched.")
        return 0
    finally:
        lock.close()

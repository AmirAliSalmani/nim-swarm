"""nim_swarm.merge — integrate approved task branches into the persistent integration branch."""

from __future__ import annotations

import argparse
from typing import Any

from .common import acquire_repo_lock, emit_event, run_cmd
from .gitops import (
    INTEGRATION_IDENTITY,
    branch_exists,
    git_head,
    git_root,
    open_integration_worktree,
    prepare_worktree,
    remove_worktree,
    sync_integration_into,
    task_has_live_commit,
    worktree_path_for,
)
from .tasks import TaskStore
from .verify import DEFAULT_FINAL_VERIFY_TIMEOUT, run_verify_cmds


def _verify_commands(doc: dict[str, Any], tasks: list[dict[str, Any]]) -> list[str]:
    cmds: list[str] = []
    for c in [*(doc.get("baseline_cmds") or []), *[c for t in tasks for c in (t.get("verify_cmds") or [])],
              *(doc.get("final_verify_cmds") or [])]:
        if c not in cmds:
            cmds.append(c)
    return cmds


def cmd_merge(args: argparse.Namespace) -> int:
    repo = git_root()
    lock = acquire_repo_lock(repo)
    try:
        store = TaskStore(repo)
        doc = store.read()
        if doc.get("spec_status") == "DEGRADED" and not args.allow_degraded:
            print("BLOCKED: spec_status is DEGRADED. Re-run with --allow-degraded after manual spec review.")
            return 1
        awaiting = [t["id"] for t in doc["tasks"] if t.get("status") == "AWAITING_APPROVAL"]
        if awaiting:
            print(f"NOTE: High-risk task(s) awaiting human approval (not merged): {awaiting}. Use 'sw approve <ID>' first.")

        integ_branch = args.target_branch
        rebuild = bool(getattr(args, "rebuild", False))
        wanted = ("APPROVED", "INTEGRATED") if rebuild else ("APPROVED",)
        to_merge = []
        for t in doc["tasks"]:
            if t.get("status") not in wanted or not t.get("branch"):
                continue
            if not task_has_live_commit(repo, t):
                print(f"WARNING: skipping {t['id']}: no verified commit on {t['branch']} (run 'sw retry {t['id']}').")
                continue
            to_merge.append(t)
        if not to_merge and not branch_exists(repo, integ_branch):
            print("No APPROVED tasks ready to merge.")
            return 0

        if rebuild:
            # Rebuild on a scratch branch; the real integration branch moves only after verify passes.
            work_branch = f"{integ_branch}-rebuild"
            integ_wt = worktree_path_for(repo, "_rebuild")
            prepare_worktree(repo, integ_wt, work_branch, git_head(repo), reset=True)
        else:
            work_branch = integ_branch
            integ_wt = open_integration_worktree(repo, integ_branch)
        try:
            sync_integration_into(repo, integ_wt)
            pre_tip = git_head(integ_wt)

            merged_ids: list[str] = []
            for t in to_merge:
                br = t["branch"]
                res = run_cmd(
                    ["git", *INTEGRATION_IDENTITY, "merge", "--no-ff", br, "-m", f"Integrate {t['id']}: {t['title']}"],
                    cwd=integ_wt, timeout=60,
                )
                if res.returncode != 0:
                    run_cmd(["git", "merge", "--abort"], cwd=integ_wt, timeout=15)
                    run_cmd(["git", "reset", "--hard", pre_tip], cwd=integ_wt, timeout=30)
                    first = ((res.stdout + "\n" + res.stderr).strip().splitlines() or ["merge failed"])[0]
                    if rebuild:
                        print(f"REBUILD ABORTED: {t['id']} conflicts ({first}); {integ_branch} left unchanged.")
                        return 1
                    store.update(t["id"], status="NEEDS_HUMAN", last_feedback=f"merge conflict on {integ_branch}: {first}")
                    emit_event(repo, "MERGE_CONFLICT", task_id=t["id"], branch=br)
                    print(f"MERGE CONFLICT on {t['id']} ({br}): {first}")
                    print(f"Rolled back {integ_branch} to {pre_tip[:8]}; not integrated: {merged_ids + [t['id']]}")
                    return 1
                merged_ids.append(t["id"])

            if not merged_ids:
                print(f"No APPROVED tasks ready to merge; {integ_branch} is in sync with HEAD at {pre_tip[:8]}.")
                return 0

            all_cmds = _verify_commands(doc, to_merge)
            ok, ci_log, _ = run_verify_cmds(integ_wt, all_cmds,
                                            timeout=int(doc.get("final_verify_timeout_seconds") or DEFAULT_FINAL_VERIFY_TIMEOUT))
            if not ok:
                run_cmd(["git", "reset", "--hard", pre_tip], cwd=integ_wt, timeout=30)
                print("INTEGRATION / FINAL ACCEPTANCE FAILED (rolled back):\n" + ci_log[-2000:])
                emit_event(repo, "FINAL_ACCEPTANCE_FAILED", tasks=merged_ids)
                return 1

            integ_head = git_head(integ_wt)
        finally:
            remove_worktree(repo, integ_wt)
            if rebuild:
                if 'integ_head' in locals():
                    run_cmd(["git", "branch", "-f", integ_branch, integ_head], cwd=repo, timeout=15)
                run_cmd(["git", "branch", "-D", work_branch], cwd=repo, timeout=15)

        for t in to_merge:
            store.update(t["id"], status="INTEGRATED", integrated_commit=integ_head)
            for suffix in ("", "race-{}-a", "race-{}-b"):
                remove_worktree(repo, worktree_path_for(repo, suffix.format(t["id"].lower()) or t["id"].lower()))
        doc = store.read()
        emit_event(repo, "MERGE_COMPLETED", tasks=merged_ids, branch=integ_branch, commit=integ_head[:8])

        remaining = [t["id"] for t in doc["tasks"] if t.get("status") != "INTEGRATED"]
        if not remaining:
            emit_event(repo, "PROJECT_COMPLETED", branch=integ_branch, commit=integ_head[:8])
        print(f"INTEGRATED {merged_ids} into '{integ_branch}' at {integ_head[:8]} (all {len(all_cmds)} verification check(s) passed). Main untouched.")
        return 0
    finally:
        lock.close()

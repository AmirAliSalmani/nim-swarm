"""nim_swarm.dispatch."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import agents
from .agents import choose_model_for_attempt, opencode_run_cmd, parse_opencode_jsonl, run_agent
from .cli import cmd_status
from .common import SPEC_FILE_NAME, SWARM_DIR_NAME, acquire_repo_lock, append_jsonl, clean_env, emit_event, read_control, run_cmd, utc_now
from .gitops import collect_modified_files, fingerprint_changes, main_repo_fingerprint, commit_worktree_changes, discard_worktree_changes, git_head, git_root, is_ancestor, prepare_worktree, remove_worktree, resolve_run_base, sync_integration, worktree_path_for
from .review import DEFAULT_REVIEW_MAX_DIFF_CHARS, SPEC_PROMPT_CHARS, call_litellm_json, clip, finalize_after_review, run_independent_review
from .scope import check_write_scope
from .skills import load_task_skills, save_skills_catalog, scan_skills
from .tasks import TaskStore, load_tasks_doc, validate_tasks_doc
from .verify import DEFAULT_VERIFY_TIMEOUT, capture_baseline, run_verify_cmds


@dataclass
class RunContext:
    repo: Path
    port: int
    token: str
    catalog: dict[str, Any]
    skip_review: bool
    run_base: str


RACEABLE_STATUSES = frozenset({"READY", "CHANGES_REQUIRED", "NEEDS_HUMAN", "NEEDS_REVIEW"})
LANES: list[tuple[str, str]] = [("worker-A", "coder"), ("worker-B", "coder-b")]


class DependencyMergeError(RuntimeError):
    """A dependency branch could not be merged onto the task's starting commit."""


def prepare_task_worktree(
    repo: Path, task: dict[str, Any], by_id: dict[str, dict[str, Any]], run_base: str, reset: bool,
    branch: str | None = None, wt: Path | None = None,
) -> tuple[Path, str]:
    """Create the task worktree at run_base plus its dependencies' commits; return (worktree, effective_base)."""
    tid = task["id"]
    branch = branch or f"agent/{tid.lower()}"
    wt = wt or worktree_path_for(repo, tid.lower())
    if not reset and wt.exists() and task.get("base_commit"):
        return wt, str(task["base_commit"])
    prepare_worktree(repo, wt, branch, run_base, reset=reset)
    if not reset and task.get("base_commit"):
        return wt, str(task["base_commit"])
    for dep_id in task.get("depends_on") or []:
        dep = by_id.get(dep_id) or {}
        dep_commit = dep.get("commit_hash")
        if not dep_commit or is_ancestor(wt, dep_commit, "HEAD"):
            continue
        res = run_cmd(
            ["git", "-c", "user.name=Swarm Worker", "-c", "user.email=swarm@local", "merge", "--no-ff",
             "-m", f"Base for {tid}: include {dep_id}", dep_commit],
            cwd=wt, timeout=60,
        )
        if res.returncode != 0:
            run_cmd(["git", "merge", "--abort"], cwd=wt, timeout=15)
            detail = (res.stdout + res.stderr).strip().splitlines()
            raise DependencyMergeError(f"{dep_id} ({dep_commit[:8]}): {detail[-1] if detail else 'merge failed'}")
    return wt, git_head(wt)


def verify_timeout(task: dict[str, Any]) -> int:
    return int(task.get("verify_timeout_seconds") or DEFAULT_VERIFY_TIMEOUT)


def apply_review_outcome(repo: Path, task: dict[str, Any], review_status: str, review_payload: dict[str, Any] | None,
                         review_meta: dict[str, Any], attempt: int, max_attempts: int) -> None:
    """Set status/feedback from an independent review and emit the matching event (shared by run and race)."""
    tid, commit = task["id"], str(task.get("commit_hash") or "")[:8]
    risk = str(task.get("risk") or "medium").lower()
    task["status"] = finalize_after_review(review_status, risk, attempt, max_attempts)
    if task["status"] == "AWAITING_APPROVAL":
        task["last_feedback"] = ""
        emit_event(repo, "APPROVAL_REQUIRED", task_id=tid, commit=commit, risk=risk)
    elif task["status"] == "APPROVED":
        task["last_feedback"] = ""
        emit_event(repo, "REVIEW_APPROVED", task_id=tid, commit=commit, reviewer=review_meta.get("actual_model"))
    elif task["status"] == "NEEDS_REVIEW":
        task["last_feedback"] = f"Independent reviewer unavailable: {review_meta.get('error')}"
        emit_event(repo, "REVIEW_UNAVAILABLE", task_id=tid, error=review_meta.get("error"))
    else:
        task["last_feedback"] = json.dumps(review_payload, indent=2)
        emit_event(repo, "REVIEW_REJECTED", task_id=tid, attempt=attempt, blocking=(review_payload or {}).get("blocking", []))


def execute_single_task(store: TaskStore, task_id: str, lane: tuple[str, str], ctx: RunContext) -> dict[str, Any]:
    repo, port, token, catalog, skip_review, run_base = ctx.repo, ctx.port, ctx.token, ctx.catalog, ctx.skip_review, ctx.run_base
    worker_label, lane_model = lane
    doc = store.read()
    task = next(t for t in doc["tasks"] if t["id"] == task_id)
    tid = task["id"]
    branch = f"agent/{tid.lower()}"
    wt = worktree_path_for(repo, tid.lower())
    max_attempts = int(task.get("max_attempts") or 3)
    attempt = int(task.get("attempts") or 0) + 1
    risk = str(task.get("risk") or "medium").lower()
    model_alias, escalated = choose_model_for_attempt(task, lane_model, attempt)
    by_id = {t["id"]: t for t in doc["tasks"]}

    try:
        wt, base_commit = prepare_task_worktree(repo, task, by_id, run_base, reset=(attempt == 1))
    except DependencyMergeError as e:
        task["status"] = "NEEDS_HUMAN"
        task["last_feedback"] = f"dependency merge conflict: {e}"
        store.update(tid, **task)
        emit_event(repo, "DEPENDENCY_CONFLICT", task_id=tid, error=str(e))
        print(f"[{tid}] dependency merge conflict: {e} | status=NEEDS_HUMAN", flush=True)
        return {"task_id": tid, "final_status": task["status"]}

    task["attempts"] = attempt
    task["status"] = "RUNNING"
    task["branch"] = branch
    task["base_commit"] = base_commit
    task["assigned_model"] = model_alias
    task["started_at"] = utc_now()
    store.update(tid, **task)

    if escalated:
        emit_event(repo, "TASK_ESCALATED", task_id=tid, attempt=attempt, model=model_alias)
    emit_event(repo, "TASK_STARTED", task_id=tid, attempt=attempt, worker=worker_label, model=model_alias, risk=risk)

    skill_block, loaded_skills, skill_warnings = load_task_skills(repo, task, catalog)
    for w in skill_warnings:
        print(f"[{tid}] SKILL WARNING: {w}", flush=True)

    spec_excerpt = (repo / SPEC_FILE_NAME).read_text(encoding="utf-8") if (repo / SPEC_FILE_NAME).exists() else ""
    prior_feedback = task.get("last_feedback") or ""
    prompt = (
        f"You are executing task {tid}: {task['title']}.\n"
        f"Contract version: {doc.get('contract_version', 1)} | Risk: {risk}.\n\n"
        f"SPEC.md:\n{clip(spec_excerpt, SPEC_PROMPT_CHARS, 'SPEC.md')[0]}\n\n"
        f"Acceptance criteria:\n"
        + "\n".join(f"- {c}" for c in task.get("acceptance_criteria", []))
        + skill_block
        + "\n\nSTRICT RULES:\n"
        f"1. You may ONLY create or modify files matching write_scope: {json.dumps(task['write_scope'])}.\n"
        f"2. Do NOT modify SPEC.md, tasks.yaml, opencode.json, or any file outside write_scope.\n"
        f"3. Do NOT run git push.\n"
        f"4. After editing, run these verification commands and ensure all pass:\n"
        + "\n".join(f"   - {c}" for c in task["verify_cmds"])
    )
    if prior_feedback:
        prompt += f"\n\nPREVIOUS ATTEMPT FEEDBACK (fix all items):\n{prior_feedback}\n"

    jsonl_log = repo / SWARM_DIR_NAME / f"{tid}_attempt{attempt}.jsonl"
    stderr_log = repo / SWARM_DIR_NAME / f"{tid}_attempt{attempt}.stderr"

    t0 = time.monotonic()
    oc_env = clean_env({"LITELLM_MASTER_KEY": token})
    oc_timeout = int(task.get("max_runtime_seconds") or 600)
    oc_rc = -1
    timed_out = False
    cmd = opencode_run_cmd(model_alias, f"{tid} [{model_alias}] #{attempt}", prompt)
    fingerprint_before = main_repo_fingerprint(repo)

    with open(jsonl_log, "w", encoding="utf-8") as fout, open(stderr_log, "w", encoding="utf-8") as ferr:
        oc_rc = run_agent(tid, cmd, cwd=wt, stdout=fout, stderr=ferr, timeout=oc_timeout, env=oc_env)
    timed_out = oc_rc == 124

    if not timed_out and oc_rc not in (0, 143) and "--standalone" not in cmd and jsonl_log.stat().st_size == 0:
        cmd_fb = [
            "opencode", "run", "--standalone", "--auto", "--archived",
            "--model", f"nim-proxy/{model_alias}", "--format", "json", prompt,
        ]
        with open(jsonl_log, "w", encoding="utf-8") as fout, open(stderr_log, "a", encoding="utf-8") as ferr:
            fb_budget = max(30, oc_timeout - (time.monotonic() - t0))
            oc_rc = run_agent(tid, cmd_fb, cwd=wt, stdout=fout, stderr=ferr, timeout=fb_budget, env=oc_env)
        timed_out = oc_rc == 124

    main_changes = fingerprint_changes(fingerprint_before, main_repo_fingerprint(repo))
    total_sec = round(time.monotonic() - t0, 2)
    oc_stats = parse_opencode_jsonl(jsonl_log)
    if oc_stats.get("session_id"):
        task["session_id"] = oc_stats["session_id"]

    changed_files = collect_modified_files(wt, base_commit)
    scope_ok, unauthorized = check_write_scope(changed_files, task["write_scope"])

    tests_passed = False
    ci_log = ""
    fail_sig = ""
    commit_hash = None
    review_status = "SKIPPED"
    review_payload: dict[str, Any] | None = None
    review_meta: dict[str, Any] = {}

    if main_changes:
        # Agents run with full user permissions; anything outside the worktree needs a human look.
        task["status"] = "NEEDS_HUMAN"
        task["last_feedback"] = ("main repository changed during this attempt (by the agent or by you): "
                                 + ", ".join(main_changes))
        emit_event(repo, "MAIN_REPO_MODIFIED", task_id=tid, attempt=attempt, paths=main_changes)
    elif timed_out:
        task["last_feedback"] = f"Worker timed out after {oc_timeout}s."
        task["status"] = "NEEDS_HUMAN" if attempt >= max_attempts else "CHANGES_REQUIRED"
        emit_event(repo, "TASK_TIMEOUT", task_id=tid, attempt=attempt, model=model_alias)
    elif not scope_ok:
        task["last_feedback"] = f"REJECTED: Unauthorized files outside write_scope: {unauthorized}. Worktree reset."
        task["commit_hash"] = None
        try:
            wt, base_commit = prepare_task_worktree(repo, task, by_id, run_base, reset=True)
            task["base_commit"] = base_commit
        except DependencyMergeError as e:
            task["last_feedback"] += f" Re-preparing worktree failed: {e}"
        task["status"] = "NEEDS_HUMAN" if attempt >= max_attempts else "CHANGES_REQUIRED"
        emit_event(repo, "SCOPE_REJECTED", task_id=tid, attempt=attempt, unauthorized=unauthorized)
    elif not changed_files:
        task["last_feedback"] = f"REJECTED: Worker produced no file changes (last_error={oc_stats.get('last_error')})."
        task["status"] = "NEEDS_HUMAN" if attempt >= max_attempts else "CHANGES_REQUIRED"
        emit_event(repo, "TASK_EMPTY", task_id=tid, attempt=attempt)
    else:
        tests_passed, ci_log, fail_sig = run_verify_cmds(wt, task["verify_cmds"], timeout=verify_timeout(task))
        if not tests_passed:
            prev_sig = task.get("last_fail_sig")
            task["last_fail_sig"] = fail_sig
            task["last_feedback"] = f"Deterministic verification failed:\n{ci_log[-3000:]}"
            emit_event(repo, "TESTS_FAILED", task_id=tid, attempt=attempt, fail_sig=fail_sig)
            if prev_sig and prev_sig == fail_sig:
                task["last_feedback"] += "\n[NO-PROGRESS DETECTOR]: Identical failure repeated. Escalating."
                task["status"] = "NEEDS_HUMAN"
                emit_event(repo, "NO_PROGRESS_HALT", task_id=tid, attempt=attempt, fail_sig=fail_sig)
            else:
                task["status"] = "NEEDS_HUMAN" if attempt >= max_attempts else "CHANGES_REQUIRED"
        else:
            emit_event(repo, "TESTS_PASSED", task_id=tid, attempt=attempt)
            skill_tags = ",".join(s["name"] for s in loaded_skills) or "none"
            commit_msg = f"{tid}: {task['title']} (attempt {attempt}, model={model_alias}, skills={skill_tags})"
            final_changes = collect_modified_files(wt, base_commit)
            _, out_of_scope = check_write_scope(final_changes, task["write_scope"])
            commit_hash = commit_worktree_changes(wt, commit_msg, [f for f in final_changes if f not in out_of_scope])
            discarded = discard_worktree_changes(wt)
            if discarded:
                emit_event(repo, "VERIFY_ARTIFACTS_DISCARDED", task_id=tid, paths=discarded)
            task["commit_hash"] = commit_hash
            task["last_fail_sig"] = ""
            emit_event(repo, "COMMIT_CREATED", task_id=tid, commit=commit_hash[:8], model=model_alias)

            if skip_review:
                # Skipping the reviewer removes a gate, so only low-risk work may auto-approve.
                review_status = "SKIPPED"
                task["review"] = {"skipped": True}
                task["status"] = "APPROVED" if risk == "low" else "AWAITING_APPROVAL"
                task["last_feedback"] = ""
                emit_event(repo, "REVIEW_SKIPPED", task_id=tid, risk=risk, status=task["status"])
            else:
                diff_res = run_cmd(["git", "diff", f"{base_commit}..{commit_hash}"], cwd=wt, timeout=30)
                review_status, review_payload, review_meta = run_independent_review(
                    repo, task, diff_res.stdout, ci_log, port, token,
                    max_diff_chars=int(doc.get("review_max_diff_chars") or DEFAULT_REVIEW_MAX_DIFF_CHARS),
                )
                task["review"] = review_payload or {"error": review_meta.get("error")}
                apply_review_outcome(repo, task, review_status, review_payload, review_meta, attempt, max_attempts)

    store.update(tid, **task)

    metric = {
        "timestamp": utc_now(),
        "task_id": tid,
        "attempt": attempt,
        "worker": worker_label,
        "logical_model": model_alias,
        "escalated": escalated,
        "risk": risk,
        "skills_used": [s["name"] for s in loaded_skills],
        "skill_hashes": {s["name"]: s["version_hash"] for s in loaded_skills},
        "oc_exit_code": oc_rc,
        "timed_out": timed_out,
        "total_seconds": total_sec,
        "input_tokens": oc_stats["input_tokens"],
        "output_tokens": oc_stats["output_tokens"],
        "reasoning_tokens": oc_stats["reasoning_tokens"],
        "tool_calls": oc_stats["tool_calls"],
        "tool_errors": oc_stats["tool_errors"],
        "api_errors": oc_stats["api_errors"],
        "changed_files": changed_files,
        "write_scope_ok": scope_ok,
        "unauthorized_files": unauthorized,
        "tests_passed": tests_passed,
        "review_status": review_status,
        "reviewer_model": review_meta.get("actual_model"),
        "reviewer_seconds": review_meta.get("total_seconds"),
        "commit": commit_hash,
        "final_status": task["status"],
    }
    append_jsonl(repo / SWARM_DIR_NAME / "metrics.jsonl", metric)
    print(
        f"[{tid}] att={attempt} {worker_label} ({model_alias}{'*ESC' if escalated else ''}) | "
        f"skills={metric['skills_used']} | {total_sec}s | scope={'OK' if scope_ok else 'FAIL'} | "
        f"tests={'PASS' if tests_passed else 'FAIL'} | review={review_status} | status={task['status']}",
        flush=True,
    )
    return metric


def install_stop_handlers(store: TaskStore) -> None:
    """SIGTERM/SIGINT: kill agent process groups, hand RUNNING tasks back (attempt refunded), exit 143."""

    def handler(signum: int, _frame: Any) -> None:
        agents.STOPPING.set()

        def release(d: dict[str, Any]) -> None:
            for t in d["tasks"]:
                if t.get("status") == "RUNNING":
                    t["attempts"] = max(0, int(t.get("attempts") or 0) - 1)
                    t["status"] = "CHANGES_REQUIRED"
                    t["last_feedback"] = "stopped by user"

        # Take the state lock before killing agents and hold it through exit: a worker whose
        # agent just died must not record that attempt before (or after) we refund it.
        with store._locked():
            killed = agents.kill_all()
            store.update_doc(release)
            emit_event(store.repo, "RUN_STOPPED", signal=signal.Signals(signum).name, killed=killed)
            print(f"\nStopped by {signal.Signals(signum).name}; killed agents: {killed or 'none'}", flush=True)
            os._exit(143)

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def run_task_safely(store: TaskStore, task_id: str, lane: tuple[str, str], ctx: RunContext) -> dict[str, Any] | None:
    """Run one task; an unexpected exception parks that task instead of killing the run."""
    attempts_before = int(store.get(task_id).get("attempts") or 0)
    try:
        return execute_single_task(store, task_id, lane, ctx)
    except Exception as e:  # noqa: BLE001 - deliberate containment boundary
        msg = f"internal error: {type(e).__name__}: {e}"

        def park(d: dict[str, Any]) -> None:
            for t in d["tasks"]:
                if t["id"] == task_id:
                    t["attempts"] = attempts_before
                    t["internal_errors"] = int(t.get("internal_errors") or 0) + 1
                    if t["internal_errors"] >= 2:
                        t["status"] = "NEEDS_HUMAN"
                    else:
                        t["status"] = "CHANGES_REQUIRED" if attempts_before else "READY"
                    t["last_feedback"] = msg

        store.update_doc(park)
        emit_event(ctx.repo, "TASK_INTERNAL_ERROR", task_id=task_id, error=msg)
        print(f"[{task_id}] {msg}", flush=True)
        return None


def baseline_ok(repo: Path, baseline: dict[str, Any], args: argparse.Namespace) -> bool:
    """A red baseline means every task would inherit failures it did not cause: stop unless overridden."""
    if baseline["all_passed"]:
        return True
    if getattr(args, "allow_failing_baseline", False):
        print("WARNING: baseline_cmds fail on the run base; continuing (--allow-failing-baseline).", flush=True)
        return True
    emit_event(repo, "BASELINE_FAILED", commit=str(baseline.get("commit"))[:8], failure_sig=baseline.get("failure_sig"))
    print(f"BASELINE FAILED at {str(baseline.get('commit'))[:8]}: baseline_cmds do not pass before any agent ran.\n"
          f"{baseline.get('log_tail', '')}\n"
          "Fix the base, or re-run with --allow-failing-baseline.", file=sys.stderr)
    return False


def runnable_tasks(store: TaskStore, in_flight: set[str]) -> list[dict[str, Any]]:
    """READY/CHANGES_REQUIRED tasks whose deps are approved; parks tasks that ran out of attempts."""
    doc = store.read()
    by_id = {t["id"]: t for t in doc["tasks"]}
    out = []
    for t in doc["tasks"]:
        if t["id"] in in_flight or t.get("status", "READY") not in ("READY", "CHANGES_REQUIRED"):
            continue
        if int(t.get("attempts") or 0) >= int(t.get("max_attempts") or 3):
            store.update(t["id"], status="NEEDS_HUMAN")
            continue
        if all(by_id.get(d, {}).get("status") in ("APPROVED", "INTEGRATED") for d in t.get("depends_on") or []):
            out.append(t)
    return out


def schedule(store: TaskStore, ctx: RunContext, max_workers: int, once: bool = False) -> None:
    """Keep every lane busy: a lane that frees up immediately takes the next runnable task."""
    lanes = LANES[:max(1, max_workers)]
    free = list(lanes)
    in_flight: dict[concurrent.futures.Future, tuple[str, tuple[str, str]]] = {}
    stop_submitting = False
    announced_pause = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        while True:
            if not stop_submitting and free:
                if read_control(ctx.repo).get("paused"):
                    if not announced_pause:
                        print("Run is PAUSED. Run 'sw resume' or click Resume in dashboard...", flush=True)
                        announced_pause = True
                    if not in_flight:
                        time.sleep(2)
                        continue
                else:
                    announced_pause = False
                    busy = {tid for tid, _ in in_flight.values()}
                    for t in runnable_tasks(store, busy):
                        if not free:
                            break
                        lane = free.pop(0)
                        print(f"[{lane[0]}] dispatching {t['id']}", flush=True)
                        in_flight[pool.submit(run_task_safely, store, t["id"], lane, ctx)] = (t["id"], lane)
            if not in_flight:
                break
            done, _ = concurrent.futures.wait(in_flight, timeout=2 if announced_pause else None,
                                              return_when=concurrent.futures.FIRST_COMPLETED)
            for fut in done:
                tid, lane = in_flight.pop(fut)
                fut.result()
                free.append(lane)
                free.sort(key=lanes.index)
                status = store.get(tid).get("status")
                emit_event(ctx.repo, "TASK_FINISHED", task_id=tid, status=status, worker=lane[0])
                if once:
                    stop_submitting = True


def cmd_run(args: argparse.Namespace) -> int:
    repo = git_root()
    port = int(os.environ.get("SWARM_PROXY_PORT", "4000"))
    token = os.environ.get("LITELLM_MASTER_KEY", "")
    if not token:
        raise RuntimeError("LITELLM_MASTER_KEY not set in environment.")

    lock = acquire_repo_lock(repo)
    try:
        catalog = scan_skills()
        save_skills_catalog(repo, catalog)
        doc = load_tasks_doc(repo)
        errs = validate_tasks_doc(doc, catalog)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1

        store = TaskStore(repo)
        install_stop_handlers(store)
        recovered_ids: list[str] = []

        def recover(d: dict[str, Any]) -> None:
            for t in d["tasks"]:
                if t.get("status") == "RUNNING":
                    t["attempts"] = max(0, int(t.get("attempts") or 0) - 1)
                    t["status"] = "CHANGES_REQUIRED" if t["attempts"] else "READY"
                    t["last_feedback"] = "Recovered from interrupted previous dispatcher run (attempt refunded)."
                    recovered_ids.append(t["id"])

        doc = store.update_doc(recover)
        recovered = len(recovered_ids)
        if recovered:
            run_cmd(["git", "worktree", "prune"], cwd=repo, timeout=15)
            emit_event(repo, "CRASH_RECOVERED", tasks=recovered)
            print(f"Recovered {recovered} interrupted task(s).")

        sync_integration(repo)
        base_commit = resolve_run_base(repo)
        baseline = capture_baseline(repo, doc, base_commit)
        if not baseline_ok(repo, baseline, args):
            return 3
        emit_event(repo, "RUN_STARTED", commit=base_commit[:8], max_workers=args.max_workers, skills_indexed=catalog["count"])
        print(f"Baseline at {base_commit[:8]} (all_passed={baseline['all_passed']}) | {catalog['count']} skills indexed.", flush=True)

        max_workers = max(1, min(2, int(args.max_workers)))
        ctx = RunContext(repo=repo, port=port, token=token, catalog=catalog, skip_review=args.skip_review, run_base=base_commit)

        schedule(store, ctx, max_workers, once=args.once)

        cmd_status(args)
        unfinished = [t["id"] for t in store.read()["tasks"] if t.get("status") not in ("APPROVED", "INTEGRATED")]
        emit_event(repo, "RUN_FINISHED", unfinished=unfinished)
        return 0 if not unfinished else 2
    finally:
        lock.close()


def cmd_race(args: argparse.Namespace) -> int:
    repo = git_root()
    port = int(os.environ.get("SWARM_PROXY_PORT", "4000"))
    token = os.environ.get("LITELLM_MASTER_KEY", "")
    if not token:
        raise RuntimeError("LITELLM_MASTER_KEY not set in environment.")

    lock = acquire_repo_lock(repo)
    try:
        catalog = scan_skills()
        save_skills_catalog(repo, catalog)
        store = TaskStore(repo)
        install_stop_handlers(store)
        doc = store.read()
        errs = validate_tasks_doc(doc, catalog)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1

        matches = [t for t in doc["tasks"] if t["id"] == args.task_id]
        if not matches:
            print(f"ERROR: Task '{args.task_id}' not found.", file=sys.stderr)
            return 1
        task = matches[0]
        by_id = {t["id"]: t for t in doc["tasks"]}
        if task.get("status", "READY") not in RACEABLE_STATUSES:
            print(f"ERROR: cannot race task in status {task.get('status')} "
                  f"(allowed: {', '.join(sorted(RACEABLE_STATUSES))}).", file=sys.stderr)
            return 1
        unapproved = [d for d in task.get("depends_on") or []
                      if by_id.get(d, {}).get("status") not in ("APPROVED", "INTEGRATED")]
        if unapproved:
            print(f"ERROR: cannot race {task['id']}: dependencies not approved yet: {unapproved}", file=sys.stderr)
            return 1
        sync_integration(repo)
        base_commit = resolve_run_base(repo)
        if not baseline_ok(repo, capture_baseline(repo, doc, base_commit), args):
            return 3
        skill_block, _, _ = load_task_skills(repo, task, catalog)
        attempt = int(task.get("attempts") or 0) + 1
        max_attempts = int(task.get("max_attempts") or 3)
        task = store.update(task["id"], status="RUNNING", attempts=attempt, started_at=utc_now())
        emit_event(repo, "RACE_STARTED", task_id=task["id"], attempt=attempt)

        def run_candidate(slot: str, model_alias: str) -> dict[str, Any]:
            branch = f"race/{task['id'].lower()}-{slot.lower()}"
            wt = worktree_path_for(repo, f"race-{task['id'].lower()}-{slot.lower()}")
            _, cand_base = prepare_task_worktree(repo, task, by_id, base_commit, reset=True, branch=branch, wt=wt)
            spec_excerpt = (repo / SPEC_FILE_NAME).read_text(encoding="utf-8") if (repo / SPEC_FILE_NAME).exists() else ""
            prompt = (
                f"Execute task {task['id']}: {task['title']}.\n"
                f"SPEC.md:\n{clip(spec_excerpt, SPEC_PROMPT_CHARS, 'SPEC.md')[0]}\n\n"
                f"Acceptance criteria:\n" + "\n".join(f"- {c}" for c in task["acceptance_criteria"])
                + skill_block
                + f"\n\nSTRICT: Only modify files matching {json.dumps(task['write_scope'])}. "
                f"Do NOT run git push. Verify with: {json.dumps(task['verify_cmds'])}."
            )
            jsonl_log = repo / SWARM_DIR_NAME / f"race_{task['id']}_{slot}.jsonl"
            t0 = time.monotonic()
            cmd = opencode_run_cmd(model_alias, f"RACE-{slot} {task['id']} [{model_alias}]", prompt)
            stderr_log = repo / SWARM_DIR_NAME / f"race_{task['id']}_{slot}.stderr"
            with open(jsonl_log, "w", encoding="utf-8") as fout, open(stderr_log, "w", encoding="utf-8") as ferr:
                rc = run_agent(f"{task['id']}#{slot}", cmd, cwd=wt, stdout=fout, stderr=ferr,
                               timeout=int(task.get("max_runtime_seconds") or 600),
                               env=clean_env({"LITELLM_MASTER_KEY": token}))
            elapsed = round(time.monotonic() - t0, 2)
            changed = collect_modified_files(wt, cand_base)
            scope_ok, unauth = check_write_scope(changed, task["write_scope"])
            tests_ok, ci_log, _ = run_verify_cmds(wt, task["verify_cmds"], timeout=verify_timeout(task)) if (scope_ok and changed) else (False, "Skipped", "")
            commit = None
            if scope_ok and tests_ok:
                final_changes = collect_modified_files(wt, cand_base)
                _, out_of_scope = check_write_scope(final_changes, task["write_scope"])
                commit = commit_worktree_changes(wt, f"race {slot}: {task['id']} ({model_alias})",
                                                 [f for f in final_changes if f not in out_of_scope])
                discard_worktree_changes(wt)
            diff_txt = run_cmd(["git", "diff", f"{cand_base}..{commit}"], cwd=wt, timeout=30).stdout if commit else ""
            append_jsonl(repo / SWARM_DIR_NAME / "metrics.jsonl", {
                "timestamp": utc_now(), "task_id": task["id"], "attempt": attempt, "worker": f"race-{slot}",
                "logical_model": model_alias, "risk": str(task.get("risk") or "medium").lower(),
                "oc_exit_code": rc, "timed_out": rc == 124, "total_seconds": elapsed,
                "changed_files": changed, "write_scope_ok": scope_ok, "unauthorized_files": unauth,
                "tests_passed": tests_ok, "commit": commit,
            })
            return {
                "slot": slot, "model": model_alias, "branch": branch, "wt": str(wt), "timed_out": rc == 124,
                "rc": rc, "elapsed": elapsed, "scope_ok": scope_ok,
                "unauthorized": unauth, "tests_ok": tests_ok, "ci_log": ci_log,
                "commit": commit, "diff": diff_txt, "base": cand_base,
            }

        print(f"Launching Blind Best-of-2 race for {task['id']} (coder vs coder-alt)...", flush=True)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fa = pool.submit(run_candidate, "A", "coder")
                fb = pool.submit(run_candidate, "B", "coder-alt")
                res_a, res_b = fa.result(), fb.result()
        except Exception as e:  # noqa: BLE001 - park the task instead of leaving it RUNNING
            msg = f"internal error: {type(e).__name__}: {e}"
            for slot in ("a", "b"):
                remove_worktree(repo, worktree_path_for(repo, f"race-{task['id'].lower()}-{slot}"))
            store.update(task["id"], status="NEEDS_HUMAN", attempts=attempt - 1, last_feedback=msg)
            emit_event(repo, "TASK_INTERNAL_ERROR", task_id=task["id"], error=msg)
            print(f"[{task['id']}] race {msg}", file=sys.stderr)
            return 1

        passing = [r for r in (res_a, res_b) if r["scope_ok"] and r["tests_ok"] and r["commit"]]
        if not passing:
            store.update(task["id"], status="NEEDS_HUMAN" if attempt >= max_attempts else "CHANGES_REQUIRED",
                         last_feedback="Blind Best-of-2: Neither candidate passed write-scope + tests.")
            return 2

        judged: dict[str, Any] | None = None
        if len(passing) == 1:
            winner = passing[0]
        else:
            sys_p = (
                "You are a blind, read-only code judge comparing Candidate A and Candidate B (both passed tests). "
                'Return ONLY valid JSON: {"winner": "A" | "B" | "NONE", "rationale": str, "blocking_issues": [str]}'
            )
            usr_p = (
                f"## TASK {task['id']}: {task['title']}\n"
                f"## CANDIDATE A DIFF\n```diff\n{clip(res_a['diff'], 18000, 'candidate A diff')[0]}\n```\n\n"
                f"## CANDIDATE B DIFF\n```diff\n{clip(res_b['diff'], 18000, 'candidate B diff')[0]}\n```\n"
            )
            ok, judged, meta = call_litellm_json(port, token, "reviewer", sys_p, usr_p)
            if not ok or not judged or judged.get("winner") not in ("A", "B"):
                store.update(task["id"], status="NEEDS_REVIEW",
                             last_feedback=f"Blind judge unavailable: {judged or meta.get('error')}")
                return 2
            winner = res_a if judged["winner"] == "A" else res_b
            print(f"Blind judge picked Candidate {winner['slot']} ({winner['model']}): {judged.get('rationale','')[:160]}")

        for cand in (res_a, res_b):
            if cand is not winner:
                remove_worktree(repo, Path(cand["wt"]))
                run_cmd(["git", "branch", "-D", cand["branch"]], cwd=repo, timeout=15)

        task.update(branch=winner["branch"], base_commit=winner["base"], commit_hash=winner["commit"],
                    assigned_model=winner["model"])
        r_status, r_payload, r_meta = run_independent_review(
            repo, task, winner["diff"], winner["ci_log"], port, token,
            max_diff_chars=int(doc.get("review_max_diff_chars") or DEFAULT_REVIEW_MAX_DIFF_CHARS))
        task["review"] = dict(r_payload or {"error": r_meta.get("error")}, judge=judged) if judged else (r_payload or {"error": r_meta.get("error")})
        apply_review_outcome(repo, task, r_status, r_payload, r_meta, attempt, max_attempts)
        store.update(task["id"], **task)
        emit_event(repo, "RACE_COMPLETED", task_id=task["id"], winner=winner["slot"], model=winner["model"], status=task["status"])
        print(f"Race {task['id']}: winner {winner['slot']} ({winner['model']}) | review={r_status} | status={task['status']}")
        return 0 if task["status"] in ("APPROVED", "AWAITING_APPROVAL") else 2
    finally:
        lock.close()

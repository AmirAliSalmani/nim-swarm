# nim-swarm Hardening (v1.5 → v1.6) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve every finding in the diagnosis (C1–C4, H1–H9, M1–M10, m1–m26) so that nim-swarm's "fail-closed, write-scope-enforced" claims are true and verified by an automated test suite.

**Architecture:** First build a test harness that drives the real CLI against throwaway git repos with a stub `opencode` and a fake LiteLLM server (Phase 0), then split `src/swarm.py` mechanically into a `nim_swarm` package under test (Phase 1). Every later fix lands test-first in the focused module that owns it. Git is the source of truth for task bases and integration; all task-state writes go through one locked read-modify-write store.

**Tech Stack:** Python ≥3.10 (dev machine: 3.14.4), PyYAML 6, stdlib `unittest`, bash, git, LiteLLM proxy, OpenCode v2.4.5, Claude Code CLI.

**Spec:** `docs/superpowers/specs/2026-12-08-nim-swarm-diagnosis.md` — every ID in it maps to a task below or to "Not doing".

## Global Constraints

- Runtime dependencies: Python stdlib + PyYAML only. Tests: stdlib `unittest` only (pytest is not installed).
- Python floor 3.10; CI runs 3.10 and 3.14.
- Full suite command: `python3 -m unittest discover -s tests -t . -v`. It must pass at the end of every task (expected-failure tests count as passing).
- Tests never touch the real `$HOME`, the real proxy on :4000, or the network: `tests/helpers.py` sets `HOME`, `PATH` (stubs first), `SWARM_WORKTREE_ROOT` (from Task 4.1 on), `SWARM_SKILLS_DIRS`, and `LITELLM_MASTER_KEY=test`.
- Work happens on branch `hardening/v1.6`, never on `main`. One commit per task; every commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Invariant kept from v1.5: swarm never modifies the user's checked-out branch; integration happens on `swarm/integration`.
- Task status names stay exactly as in v1.5 (`READY, RUNNING, CHANGES_REQUIRED, AWAITING_APPROVAL, APPROVED, INTEGRATED, NEEDS_REVIEW, NEEDS_HUMAN, FAILED`).

## Review Focus

1. **User edits the main repo while a run is in progress.** The H6 tamper check must name the changed paths and say it may have been the user, not just say "tampered" → test in Task 6.1.
2. **Task IDs differing only by case** (`Api-1` vs `api-1`) map to the same branch `agent/api-1` → validation rejects case-insensitive duplicates → test in Task 3.1.
3. **Detached HEAD or a default branch not named `main`** when running `sw run`/`sw merge` → base resolution works off commits, not branch names → test in Task 2.1.
4. **Paths with spaces or non-ASCII characters** in `write_scope` and in changed files → committed and scope-checked correctly → test in Task 2.3.
5. **Dashboard polled while `tasks.yaml` is missing or invalid YAML** → `/api/state` returns 200 with an `error` field, not a dropped connection → test in Task 3.2.

## Open Decisions (need the user's call before the named task; defaults in brackets)

- **D1 (Task 8.1):** License [MIT].
- **D2 (Task 8.1):** How README addresses the dual-account / rate-limit terms question (m26) [neutral note: "check NVIDIA's API terms before using two accounts"].
- **D3 (Task 7.3):** Whether the `"http" + "://"` string splitting (m9) is a workaround for a hook or scanner [keep as-is, add a one-line comment explaining it].

## Not Doing (recorded so every spec ID is accounted for)

- **Full OS sandbox for agents (part of H6):** `bwrap` is available, but OpenCode needs writable state/config dirs and network access; a correct profile is its own project. This plan adds main-repo tamper detection and honest README wording instead.
- **Removing the master key from worker env (part of H6):** OpenCode needs a key to reach the proxy; per-worker keys need LiteLLM virtual keys + a database.
- **Exact "actual model" attribution for agent runs (part of M4):** needs LiteLLM spend logging/DB. Mitigated by removing the silent architect→coder downgrade (Task 6.2).
- **M3 lane leak:** kept by design as a fallback; documented in README (Task 8.1).

## File Structure (after Phase 1)

```
src/nim_swarm/
  __init__.py          __version__
  __main__.py          `sys.exit(main())`
  common.py            constants, utc_now, clean_env, atomic writes, append_jsonl, emit_event,
                       read_control, set_paused, run_cmd, check_proxy_health, acquire_repo_lock
  gitops.py            git_root/head/current_branch, collect_modified_files, worktree_path_for,
                       prepare_worktree, remove_worktree, commit_worktree_changes (+ resolve_run_base, branch_contains)
  scope.py             normalize_rel, path_matches_pattern, scopes_overlap, check_write_scope
  tasks.py             load_tasks_doc, save_tasks_doc, validate_tasks_doc (+ TaskStore)
  skills.py            skill_search_roots, parse_frontmatter, scan_skills, save_skills_catalog, load_task_skills
  verify.py            run_verify_cmds, capture_baseline (+ failure_signature)
  agents.py            parse_opencode_jsonl, opencode_run_cmd, choose_model_for_attempt, throttle_aggregate_rpm
  review.py            call_litellm_json, run_independent_review (+ clip, finalize_after_review)
  dispatch.py          execute_single_task, cmd_run, cmd_race (+ scheduler)
  merge.py             cmd_merge
  cli.py               write_vscode_tasks, cmd_init/skills/validate/status/pause/resume/approve/retry/watch, main
  templates/opencode.json   (Task 7.4; single source for OpenCode config)
  dashboard/server.py  cmd_ui, compute_effectiveness
  dashboard/index.html     (moved out of the Python string)
tests/
  helpers.py, fixtures/bin/opencode, fixtures/fake_litellm.py, test_*.py
uninstall.sh, requirements.txt, LICENSE, .github/workflows/ci.yml
```

`src/swarm.py`, `opencode/opencode.example.json` are deleted (Tasks 1.1, 7.4).

---

## Phase 0 — Safety net

Goal: reproduce the current behaviour (good and bad) automatically before changing anything.

### Task 0.1: Test harness, stub agent, fake LiteLLM

**Files:**
- Create: `tests/__init__.py`, `tests/helpers.py`, `tests/fixtures/bin/opencode` (Python, executable), `tests/fixtures/fake_litellm.py`, `tests/test_e2e_happy.py`

**Interfaces:**
- Produces (`tests/helpers.py`):
  - `ROOT: Path` (repo root); `SWARM_ENTRY: list[str]` = `[sys.executable, str(ROOT/"src/swarm.py")]` in this phase.
  - `make_repo(tmp: Path) -> Path` — `git init -b main`, commits `.gitignore` containing `.swarm/`.
  - `write_tasks(repo: Path, tasks: list[dict], commit: bool = True, **doc_fields) -> None` — fills defaults `status: READY, risk: low, depends_on: [], acceptance_criteria: ["x"], max_attempts: 3`; doc defaults `contract_version: 1, spec_status: NORMAL, baseline_cmds: [], final_verify_cmds: []`.
  - `run_swarm(repo: Path, *args: str, env: dict | None = None, plan: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess` — env: `PATH=<fixtures/bin>:$PATH`, `HOME=<tmp>/home`, `SWARM_SKILLS_DIRS=<tmp>/noskills`, `LITELLM_MASTER_KEY=test`, `FAKE_OC_PLAN=<json file written from plan>`.
  - `tasks_by_id(repo: Path) -> dict[str, dict]`; `events(repo: Path) -> list[dict]`; `cleanup_worktrees(repo: Path) -> None` (removes every path from `git worktree list --porcelain` except the repo).
  - `start_fake_litellm(tmp: Path, contents: list[str]) -> FakeLLM` with `.port: int`, `.requests() -> list[dict]`, `.stop()`.
- Produces (stub `opencode`): reads the prompt (last argv), task id from regex `task (\S+?):`, model from `--model nim-proxy/<alias>`. Looks up `plan["<ID>@<alias>"]` then `plan["<ID>"]`. Keys: `write: {relpath: content}` (content token `@exists:<relpath>` → `yes`/`no`), `write_abs: {abspath: content}`, `sleep: float`, `rc: int`. Writes its pid to `$FAKE_OC_PIDDIR/<ID>.pid` if set. Prints one `step_finish` JSONL line. `opencode pair` sleeps 60s; `opencode service ...` exits 0.
- Produces (`fake_litellm.py`): `GET /health/liveliness` → 200; `POST /v1/chat/completions` → OpenAI-shaped response whose `content` is the next string from the script (last one repeats); appends each request body to a JSONL log.

- [ ] **Step 1:** Write `tests/test_e2e_happy.py::test_two_independent_tasks_approved_and_merged`: tasks A (`src/a.py`) and B (`src/b.py`), fake reviewer returns `{"status":"APPROVE","blocking":[],"major":[],"minor":[],"security":[],"missing_tests":[],"recommendation":"MERGE"}`; run with `SWARM_PROXY_PORT=<fake port>`; assert both `APPROVED`, then `merge` rc 0, `git ls-tree -r --name-only swarm/integration` contains both files, and `git rev-parse main` is unchanged.
- [ ] **Step 2:** Write the helpers, stub and fake server.
- [ ] **Step 3:** Run `python3 -m unittest tests.test_e2e_happy -v` → PASS.
- [ ] **Step 4:** Commit `test: add CLI harness with stub opencode and fake LiteLLM`.

### Task 0.2: Pin the known bugs as expected failures

**Files:** Create `tests/test_e2e_regressions.py`

Each test is decorated `@unittest.expectedFailure`; the task that fixes the bug removes the decorator.

- [ ] **Step 1:** Write the tests:
  - `test_dependent_task_sees_dependency_code` (C1): A writes `src/a.py`; B depends on A and writes `src/b.py` = `a_present=@exists:src/a.py`; `--skip-review`; assert `git show agent/b:src/b.py` == `a_present=yes\n`.
  - `test_second_merge_keeps_first` (C2): run+merge A; add C; run+merge; assert `src/a.py` and `src/c.py` both on `swarm/integration`.
  - `test_verify_artifacts_not_committed` (C3): A's `verify_cmds: ["mkdir -p build && echo x > build/out.txt"]`; assert `build/out.txt` not in `git ls-tree -r agent/a`.
  - `test_followup_task_may_touch_integrated_files` (H1b): after A (`src/a.py`) is INTEGRATED, add A2 with scope `["src/a.py"]`; `validate` rc 0.
  - `test_missing_worktree_dir_recovers` (H2): A with `verify_cmds: ["false"]`, `run --once`; `shutil.rmtree` A's worktree dir; `run --once` again; assert A's status is not `RUNNING` and stderr has no `SWARM ERROR`.
- [ ] **Step 2:** Run the suite → all `expected failure`, nothing `unexpected success`.
- [ ] **Step 3:** Commit `test: pin C1 C2 C3 H1b H2 as expected failures`.

### Task 0.3: CI workflow

**Files:** Create `.github/workflows/ci.yml`, `requirements.txt` (`PyYAML>=6.0`)

- [ ] **Step 1:** Workflow on push/PR: matrix python `3.10`, `3.14`; `pip install -r requirements.txt`; `git config --global user.name/email`; run the full suite; `bash -n bin/swarm bin/cswarm install.sh`; `sudo apt-get install -y shellcheck && shellcheck bin/swarm bin/cswarm install.sh`.
- [ ] **Step 2:** Verify locally: `python3 -c "import yaml;yaml.safe_load(open('.github/workflows/ci.yml'))"` succeeds. CI itself is verified on first push (Task 8.3).
- [ ] **Step 3:** Commit `ci: run unittest suite and shell checks`.

**Phase 0 gate:** full suite green (5 expected failures). (m22 started.)

---

## Phase 1 — Package split (no behaviour change)

### Task 1.1: Split `src/swarm.py` into `src/nim_swarm/`

**Files:**
- Create: every module in "File Structure" above, with functions moved verbatim (names unchanged). `DASHBOARD_HTML` becomes `dashboard/index.html`, loaded with `Path(__file__).with_name("index.html").read_text()`.
- Delete: `src/swarm.py`
- Modify: `tests/helpers.py` (`SWARM_ENTRY = [sys.executable, "-m", "nim_swarm"]`, env adds `PYTHONPATH=<ROOT>/src`); `bin/swarm` (`PYTHONPATH="$SHARE_DIR" "$py_bin" -m nim_swarm …` everywhere it ran `swarm.py`); `install.sh` (`rm -rf "$SHARE/nim_swarm" && cp -r "$ROOT/src/nim_swarm" "$SHARE/"`)
- Modify: `dashboard/server.py` builds actions with `[sys.executable, "-m", "nim_swarm", …]` and passes `PYTHONPATH` through, instead of the hardcoded `~/.local/bin/sw` (needed so tests drive the dashboard).
- Test: `tests/test_package.py`

- [ ] **Step 1:** Write `test_all_v15_functions_importable`: for each module, `getattr` every function listed in File Structure (no "+" items) succeeds; `test_cli_help_lists_all_commands`: `-m nim_swarm --help` output contains each of `init skills validate status watch pause resume approve retry ui run race merge`.
- [ ] **Step 2:** Run → FAIL (`No module named nim_swarm`).
- [ ] **Step 3:** Do the move. Module globals shared across modules (`STATE_LOCK`, `RPM_LOCK`, `REQUEST_TIMESTAMPS`) live in `common.py`.
- [ ] **Step 4:** Run full suite → same results as the Phase 0 gate.
- [ ] **Step 5:** Verify `wc -l src/nim_swarm/*.py src/nim_swarm/dashboard/*` — no module over ~450 lines.
- [ ] **Step 6:** Commit `refactor: split swarm.py into nim_swarm package`. (m23)

**Phase 1 gate:** suite identical to Phase 0; `bash -n bin/swarm install.sh` OK.

---

## Phase 2 — Critical correctness (git state as source of truth)

### Task 2.1: Run base resolution and dependency-aware worktrees (C1, M10)

**Files:** Modify `gitops.py`, `dispatch.py`; Test `tests/test_dispatch.py`, `tests/test_e2e_regressions.py`

**Interfaces:**
- Produces `gitops.resolve_run_base(repo: Path, integ_branch: str = "swarm/integration") -> str`: commit SHA. No integration branch → `HEAD`. Integration is an ancestor of HEAD → `HEAD`. HEAD is an ancestor of integration → integration tip. Otherwise raise `RuntimeError("HEAD and swarm/integration have diverged; run 'sw merge' to sync them")`.
- Produces `gitops.branch_contains(repo: Path, branch: str, commit: str) -> bool` (`git merge-base --is-ancestor`).
- Produces `dispatch.DependencyMergeError(RuntimeError)`.
- Produces `dispatch.prepare_task_worktree(repo: Path, task: dict, by_id: dict[str, dict], run_base: str, reset: bool) -> tuple[Path, str]`: creates the worktree at `run_base`, then `git merge --no-ff` each `depends_on` branch whose `commit_hash` is not already contained in `run_base` (in listed order), and returns `(worktree, effective_base)` where `effective_base` is HEAD after those merges. On conflict: `git merge --abort`, raise `DependencyMergeError`. With `reset=False` and an existing worktree: returns `(wt, task["base_commit"])` unchanged.
- `cmd_run`/`cmd_race` use `resolve_run_base` instead of `git_head`; `task["base_commit"] = effective_base` (so diffs and scope checks cover only the task's own changes).

- [ ] **Step 1:** Write tests in `test_dispatch.py`: `test_resolve_base_without_integration_is_head`, `test_resolve_base_prefers_integration_ahead_of_head`, `test_resolve_base_diverged_raises`, `test_resolve_base_detached_head` (Review Focus 3: `git checkout --detach`, returns that commit), `test_dependency_conflict_marks_needs_human` (A writes `src/x.py` and is APPROVED; the user then commits a different `src/x.py` on `main`; B depends on A; on the next run, merging `agent/a` onto the new base conflicts → B ends `NEEDS_HUMAN` with feedback containing `dependency merge conflict`, `attempts == 0`), `test_dependent_scope_excludes_dependency_files` (B's `changed_files` metric doesn't list `src/a.py`).
- [ ] **Step 2:** Remove `@expectedFailure` from `test_dependent_task_sees_dependency_code`. Run → new tests FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Commit `fix(dispatch): build dependent tasks on their dependencies (C1)`.

### Task 2.2: Persistent, atomic integration branch (C2, M10)

**Files:** Modify `merge.py`, `cli.py` (argparse); Test `tests/test_merge.py`, `tests/test_e2e_regressions.py`

**Interfaces:**
- `sw merge` behaviour:
  1. If `swarm/integration` exists, check out its worktree **without reset**; else create it at HEAD.
  2. If HEAD is not an ancestor of the integration tip, merge HEAD into integration first ("sync").
  3. Record `pre_tip`. Merge each `APPROVED` task branch. On the first conflict: `merge --abort`, `git reset --hard pre_tip`, set that task to `NEEDS_HUMAN` with feedback `merge conflict on swarm/integration: <stderr first line>`, print merged-so-far (rolled back) and conflicted IDs, rc 1.
  4. Run verify commands; on failure `git reset --hard pre_tip`, rc 1, statuses unchanged.
- New flag `--rebuild`: delete and recreate integration from HEAD, merge `APPROVED` + `INTEGRATED` tasks.

- [ ] **Step 1:** Write tests: `test_failed_final_verify_leaves_integration_unchanged` (`final_verify_cmds: ["false"]`; integration tip before == after), `test_merge_conflict_rolls_back_and_flags_task`, `test_merge_syncs_new_main_commits` (commit `README` to main after merge 1; merge 2 contains it), `test_rebuild_reintegrates_everything`.
- [ ] **Step 2:** Remove `@expectedFailure` from `test_second_merge_keeps_first`. Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Commit `fix(merge): keep swarm/integration across merges and roll back failures (C2, M10)`.

### Task 2.3: Scope check after verification; commit only in-scope paths (C3)

**Files:** Modify `gitops.py`, `dispatch.py`; Test `tests/test_dispatch.py`, `tests/test_e2e_regressions.py`

**Interfaces:**
- `gitops.commit_worktree_changes(wt: Path, message: str, paths: list[str]) -> str` — stages only `git add -A -- <paths>` (all paths after `--`; empty list → no commit, return HEAD).
- `gitops.discard_worktree_changes(wt: Path) -> list[str]` — returns the discarded paths, then `git checkout -- .` and `git clean -fdq` (no `-x`).
- In `execute_single_task`, after verify passes: recollect changes; commit the in-scope ones; discard the rest; emit `VERIFY_ARTIFACTS_DISCARDED(task_id, paths)` if any.

- [ ] **Step 1:** Write `test_out_of_scope_tracked_file_modified_by_verify_is_discarded` (a tracked `README` is overwritten by verify → not in the task commit, and the worktree is clean afterwards), `test_paths_with_spaces_and_unicode` (Review Focus 4: scope `["src/my file.py", "src/ü.py"]`, both committed).
- [ ] **Step 2:** Remove `@expectedFailure` from `test_verify_artifacts_not_committed`. Run → FAIL.
- [ ] **Step 3:** Implement. Race mode (`cmd_race`) uses the same helper.
- [ ] **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Commit `fix(dispatch): re-check scope after verify and commit only in-scope files (C3)`.

### Task 2.4: Segment-aware scope matching and collision rules (H1a, H1b)

**Files:** Modify `scope.py`, `tasks.py`; Test `tests/test_scope.py`, `tests/test_validate.py`

**Interfaces:**
- `path_matches_pattern(rel_path: str, pattern: str) -> bool` — new semantics: `*`, `?`, `[...]` match within one path segment only; `**` as a whole segment matches zero or more segments; a pattern without glob characters matches that exact path or anything below it (directory prefix), as in v1.5.
- `scopes_overlap(a: list[str], b: list[str]) -> list[tuple[str, str]]` — exact intersection test. A glob-free pattern `p` is treated as the two alternatives `p` and `p/**`. Algorithm (segments lists `P`, `Q`):
  ```
  inter(P, Q):
    if not P and not Q: True
    if P and P[0] == "**": return inter(P[1:], Q) or (Q and inter(P, Q[1:]))   # Q[0] consumed by **
    symmetric for Q[0] == "**"
    if not P or not Q: False
    seg_ok = (no glob in P[0] and fnmatchcase(P[0], Q[0])) or (no glob in Q[0] and fnmatchcase(Q[0], P[0])) or (both have globs)
    return seg_ok and inter(P[1:], Q[1:])
  ```
  (Both-glob segments are assumed to intersect: conservative.)
- `validate_tasks_doc` skips collision pairs where either task's status is `INTEGRATED`.

- [ ] **Step 1:** Write table tests:
  ```python
  MATCH = [("src/foo/x.py","src/*.py",False), ("src/x.py","src/*.py",True),
           ("src/foo/x.py","src/**/*.py",True), ("src/x.py","src/**/*.py",True),
           ("src/x.py","src",True), ("srcx/a","src",False), ("docs/a/b.md","**/*.md",True)]
  OVERLAP = [(["src/*.py"],["src/foo/**"],False), (["src/**"],["src/foo/x.py"],True),
             (["src/*.py"],["src/a.py"],True), (["src"],["src/a.py"],True),
             (["src/a.py"],["src/b.py"],False), (["**/*.md"],["docs/x.md"],True),
             (["src/[ab].py"],["src/c.py"],False), (["src/*.py"],["src/*_test.py"],True)]
  ```
  plus `test_validate_ignores_integrated_tasks_for_collisions`.
- [ ] **Step 2:** Remove `@expectedFailure` from `test_followup_task_may_touch_integrated_files`. Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Commit `fix(scope): segment-aware globs and exact overlap detection (H1)`.

### Task 2.5: Approval requires a live commit on the task branch (H7)

**Files:** Modify `dispatch.py` (the scope-violation path sets `commit_hash = None`), `cli.py` (`cmd_approve`), `merge.py`; Test `tests/test_cli.py`

**Interfaces:** `cmd_approve` refuses (rc 1, message `no verified commit on <branch>`) unless `commit_hash` is set, `branch_contains(repo, branch, commit_hash)` is true, and the branch tip ≠ `base_commit`. `cmd_merge` skips (and warns about) any APPROVED task failing the same check.

- [ ] **Step 1:** Write `test_approve_rejects_after_scope_reset` (attempt 1 passes tests but the reviewer rejects; attempt 2 writes out of scope → reset; `approve` rc 1) and `test_merge_skips_task_with_empty_branch`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Commit `fix(approve): require the approved commit to be on the task branch (H7)`.

**Phase 2 gate:** C1, C2, C3, H1a, H1b, H7 tests green; 1 expected failure left (H2).

---

## Phase 3 — Dashboard security

### Task 3.1: Strict task IDs (supports M8, Review Focus 2)

**Files:** Modify `tasks.py`; Test `tests/test_validate.py`

- [ ] **Step 1:** Tests: IDs `A-1`, `task_2.v3` valid; `x'y`, `a b`, `<b>`, `""`, 65 characters invalid (error contains `invalid id`); `Api-1` + `api-1` → error contains `case-insensitive duplicate`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** In `validate_tasks_doc`, enforce regex `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` and case-insensitive uniqueness. **Step 4:** PASS.
- [ ] **Step 5:** Commit `fix(validate): restrict task id charset and reject case-insensitive duplicates`.

### Task 3.2: Token, Host, and Content-Type checks; robust handlers (C4, M9)

**Files:** Modify `dashboard/server.py`, `dashboard/index.html`, `cli.py` (ui args); Test `tests/test_dashboard.py`

**Interfaces:**
- `cmd_ui` creates `token = secrets.token_urlsafe(32)` and serves `index.html` with `{{SWARM_TOKEN}}` replaced inside `<meta name="swarm-token" content="…">`. The JS sends `X-Swarm-Token` on every `/api/*` fetch.
- `server.check_request(headers, method: str, path: str, token: str, allowed_hosts: set[str]) -> int | None` — returns an HTTP error code or `None` if allowed. Rules: Host not in `allowed_hosts` → 403; `/api/*` without a matching token (`hmac.compare_digest`) → 403; a POST whose Content-Type isn't `application/json` → 415.
- `allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}`; `--host` other than loopback requires the new `--allow-remote` flag (else rc 2), and adds `f"{host}:{port}"`.
- Malformed JSON body or bad `Content-Length` → 400 JSON. All handler exceptions → 500 JSON `{"error": ...}` (traceback goes to `.swarm/ui.log`, see Task 7.3).
- The `pair` action becomes a background job (`start_bg_job`), never a blocking `run_cmd`.
- `/api/state` with a missing or unparsable `tasks.yaml` → 200 with `"tasks": []` and `"error": "<message>"` (Review Focus 5).

- [ ] **Step 1:** Tests (start the server as a subprocess on a free port with `--no-open`; scrape the token from `GET /`): `test_post_without_token_forbidden` (403, no `control.json`), `test_text_plain_post_rejected` (415, even with token), `test_foreign_host_forbidden` (`/api/state` with `Host: evil.example:<port>` → 403), `test_valid_pause_accepted`, `test_malformed_json_400`, `test_pair_returns_immediately` (< 2s, output starts with `Started`), `test_state_with_broken_tasks_yaml`, `test_remote_host_requires_flag`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Manual check: `sw ui` in a scratch repo, open it in the Browser pane, confirm buttons still work (pause/resume/validate) and no console errors.
- [ ] **Step 6:** Commit `fix(ui): require session token, loopback Host, and JSON POSTs (C4, M9)`.

### Task 3.3: Safe rendering (M8)

**Files:** Modify `dashboard/index.html`; Test `tests/test_dashboard.py`

- [ ] **Step 1:** Tests: `test_index_has_no_inline_handlers` (`"onclick=" not in index.html`); `test_esc_escapes_quotes` (skip unless `node` is on PATH: extract `function esc` from the HTML, run with node on `` `<a href="x" onclick='y'>&` `` → contains no raw `<`, `"`, or `'`).
- [ ] **Step 2:** Run → FAIL. **Step 3:** `esc` escapes `& < > " '`; buttons use `data-action` / `data-task` attributes plus one delegated `click` listener. **Step 4:** PASS.
- [ ] **Step 5:** Manual check: in the Browser pane, the Diff/Retry/Race/Approve buttons work.
- [ ] **Step 6:** Commit `fix(ui): escape quotes and drop inline handlers (M8)`.

**Phase 3 gate:** the earlier live CSRF probe (cross-origin `text/plain` POST) now returns 415/403.

---

## Phase 4 — State, concurrency, and process control

### Task 4.1: Worktree root and stale-worktree recovery (H2, m5, M7)

**Files:** Modify `common.py`, `gitops.py`, `dispatch.py`, `tests/helpers.py`; Test `tests/test_dispatch.py`, `tests/test_e2e_regressions.py`

**Interfaces:**
- `common.worktree_root() -> Path`: `$SWARM_WORKTREE_ROOT`, else `${XDG_CACHE_HOME:-~/.cache}/nim-swarm/wt`; created with mode `0o700`. Replaces `WORKTREE_ROOT`. Helpers set `SWARM_WORKTREE_ROOT=<tmp>/wt`.
- `prepare_worktree` runs `git worktree prune` before `worktree add`.
- Crash recovery (task `RUNNING` at start): refund the attempt (`attempts -= 1`, minimum 0), `git worktree prune`, status `CHANGES_REQUIRED` (or `READY` if `attempts == 0`).

- [ ] **Step 1:** Tests: `test_worktree_root_env_override`, `test_worktree_root_default_under_cache` (with `HOME` set), `test_crash_recovery_refunds_attempt` (seed `RUNNING, attempts: 1` → after `run --once` the metrics show `attempt: 1`).
- [ ] **Step 2:** Remove `@expectedFailure` from `test_missing_worktree_dir_recovers`. Run → FAIL.
- [ ] **Step 3:** Implement. **Step 4:** Run full suite → PASS (no expected failures remain).
- [ ] **Step 5:** Commit `fix(worktree): prune stale worktrees, move root out of /tmp, refund crashed attempts (H2, m5, M7)`.

### Task 4.2: TaskStore — one locked read-modify-write path (H4)

**Files:** Modify `tasks.py`, `dispatch.py`, `merge.py`, `cli.py`; Test `tests/test_taskstore.py`

**Interfaces:**
```python
class TaskStore:
    def __init__(self, repo: Path) -> None
    def read(self) -> dict                                   # deep copy of a fresh load
    def get(self, tid: str) -> dict                          # deep copy
    def update(self, tid: str, **fields) -> dict             # lock, reload, apply, save; returns copy
    def update_doc(self, fn: Callable[[dict], None]) -> dict # same, arbitrary mutation
```
Locking: a module-level `threading.RLock` plus `fcntl.flock(LOCK_EX)` on `.swarm/state.lock` for the whole reload→apply→save. All writers (`execute_single_task`, scheduler, race, merge, approve, retry, pause bookkeeping) use the store; worker threads never hold a shared `doc`. `execute_single_task(store: TaskStore, task_id: str, lane: str, ctx: RunContext) -> dict`, where `RunContext` is a dataclass with `repo, port, token, catalog, skip_review: bool, run_base: str`.

- [ ] **Step 1:** Tests: `test_concurrent_thread_updates_not_lost` (2 threads × 200 `update` calls incrementing distinct counter fields → both 200, file parses); `test_cross_process_update_not_lost` (a child process does 100 updates while the parent does 100 → both counts present); `test_approve_during_run_not_lost` (end-to-end: Y is `AWAITING_APPROVAL` from a prior run; start `run` with X sleeping 3s in the background; `approve Y` while it runs; after the run finishes Y is `APPROVED`).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run full suite → PASS.
- [ ] **Step 5:** Commit `fix(state): route all task writes through a locked TaskStore (H4)`.

### Task 4.3: Contain internal errors per task (H2 general)

**Files:** Modify `dispatch.py`; Test `tests/test_dispatch.py`

**Interfaces:** `dispatch.run_task_safely(store, task_id, lane, ctx) -> dict | None` wraps `execute_single_task`. On any exception: emit `TASK_INTERNAL_ERROR(task_id, error)`, refund the attempt, `internal_errors += 1`, status `CHANGES_REQUIRED` (or `NEEDS_HUMAN` once `internal_errors >= 2`), `last_feedback = "internal error: <type>: <msg>"`. The other lane keeps running.

- [ ] **Step 1:** Test `test_internal_error_does_not_kill_run`: two independent tasks; make worktree creation fail for task E only (pre-create a regular *file* at E's worktree path); assert the other task is `APPROVED`, E is `NEEDS_HUMAN` with `attempts == 0` after two runs, and there is no `RUNNING` status.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(dispatch): isolate per-task internal errors`.

### Task 4.4: Stop means stop (H5)

**Files:** Modify `agents.py`, `dispatch.py`, `dashboard/server.py`; Test `tests/test_dispatch.py`

**Interfaces:**
- Agents start with `subprocess.Popen(..., start_new_session=True)`. `agents.ACTIVE: dict[str, int]` (task id → pid) under a lock, plus `agents.kill_all(sig=signal.SIGTERM, grace: float = 5.0) -> list[str]` (killpg, then SIGKILL after the grace period; returns task ids).
- `cmd_run`/`cmd_race` install SIGTERM/SIGINT handlers: `kill_all()`, mark those tasks `CHANGES_REQUIRED` with the attempt refunded and `last_feedback = "stopped by user"`, emit `RUN_STOPPED`, exit 143.
- The dashboard starts jobs with `start_new_session=True`; `stop_job` sends SIGTERM to the job's process group.

- [ ] **Step 1:** Test `test_sigterm_kills_agents_and_resets_tasks`: stub sleeps 30s and writes its pid (`FAKE_OC_PIDDIR`); start `run` with Popen; wait for the pid file; SIGTERM the run; within 8s the stub pid is gone (`os.kill(pid, 0)` raises), the task is `CHANGES_REQUIRED` with `attempts == 0`, and the run's rc is 143.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(run): terminate agent process groups on stop (H5)`.

### Task 4.5: Continuous lane scheduler (M5)

**Files:** Modify `dispatch.py`; Test `tests/test_dispatch.py`

**Interfaces:** `dispatch.schedule(store: TaskStore, ctx: RunContext, max_workers: int) -> None` keeps lanes `[("worker-A","coder"), ("worker-B","coder-b")][:max_workers]`. Whenever a lane is free and a runnable task (deps `APPROVED`/`INTEGRATED`, not in flight, attempts < max) exists, submit it on that lane; wait with `FIRST_COMPLETED`; stop when nothing is in flight and nothing is runnable; respect pause between submissions. Emit `TASK_FINISHED(task_id, status)` after each task. `--once` = stop submitting after the first completion.

- [ ] **Step 1:** Test `test_free_lane_picks_up_next_task`: T1 sleeps 4s; T2 and T3 instant and independent; in `events.jsonl` order, `TASK_STARTED T3` comes before `TASK_FINISHED T1`; T3 ran on the lane T2 freed.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `perf(run): replace waves with a continuous two-lane scheduler (M5)`.

**Phase 4 gate:** no expected failures remain; full suite green 3 times in a row (`for i in 1 2 3; do python3 -m unittest discover -s tests -t . || break; done`) to catch flakiness.

---

## Phase 5 — Review and gate integrity

### Task 5.1: Shared finalize logic; race mode through the same gates (H3)

**Files:** Modify `review.py`, `dispatch.py`, `merge.py`; Test `tests/test_race.py`

**Interfaces:**
- `review.finalize_after_review(review_status: str, risk: str, attempt: int, max_attempts: int) -> str` returns the new status: `APPROVE` → `AWAITING_APPROVAL` if risk is high, else `APPROVED`; `NEEDS_REVIEW` → `NEEDS_REVIEW`; `CHANGES_REQUIRED` → `NEEDS_HUMAN` if `attempt >= max_attempts`, else `CHANGES_REQUIRED`. Used by the normal path and race.
- Race: per-candidate `TimeoutExpired` → candidate failed (`timed_out: true`). Two passing → judge picks a winner → the winner then goes through `run_independent_review` → `finalize_after_review`. One passing → review → finalize. Increments `attempts`; writes one metrics row per candidate (`worker: "race-A"/"race-B"`); removes the losing worktree and deletes its `race/…` branch. `cmd_merge` removes `race-<id>-*` worktrees of merged tasks.

- [ ] **Step 1:** Tests (stub keyed by `ID@coder` / `ID@coder-alt`; fake reviewer scripted): `test_race_single_pass_high_risk_awaits_approval`, `test_race_two_pass_judge_then_review_rejects` (judge `{"winner":"A",…}`, then review `CHANGES_REQUIRED` → `CHANGES_REQUIRED`), `test_race_candidate_timeout_handled` (`max_runtime_seconds: 2`, B sleeps 10 → A wins, rc 0, no traceback), `test_race_cleans_loser`, plus unit tests for the `finalize_after_review` table.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(race): apply review and high-risk gates; handle timeouts (H3)`.

### Task 5.2: No silent truncation (H9, m20)

**Files:** Modify `review.py`, `dispatch.py`, `tasks.py`; Test `tests/test_review.py`

**Interfaces:**
- `review.clip(text: str, limit: int, label: str) -> tuple[str, bool]` — when cut, appends `\n[TRUNCATED: showing {limit} of {len} chars of {label}]`.
- Doc-level `review_max_diff_chars` (default `60000`, validated as a positive int). Diff over the limit → `NEEDS_REVIEW` without calling the model, error `diff exceeds review_max_diff_chars (N > limit)`.
- SPEC to reviewer and worker: limit `20000`, via `clip` (notice included). CI log: keep the **last** 8000 chars, via `clip`.
- A non-JSON reviewer reply → error `reviewer returned non-JSON content (response_format may be unsupported or dropped): <first 120 chars>`.

- [ ] **Step 1:** Tests: `test_clip_marks_truncation`, `test_oversized_diff_needs_review_without_model_call` (fake LLM `requests()` is empty), `test_non_json_review_message`.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(review): fail closed on oversized diffs and label truncation (H9, m20)`.

### Task 5.3: Baseline in a clean worktree, enforced (H8)

**Files:** Modify `verify.py`, `dispatch.py`, `cli.py`; Test `tests/test_verify.py`

**Interfaces:** `capture_baseline(repo: Path, doc: dict, run_base: str) -> dict` runs in `worktree_path_for(repo, "baseline")` checked out at `run_base`, then removes it. `cmd_run` exits rc 3 with `BASELINE FAILED` (and no `TASK_STARTED` events) unless `--allow-failing-baseline` is given.

- [ ] **Step 1:** Tests: `test_failing_baseline_blocks_run`, `test_allow_failing_baseline_flag`, `test_baseline_ignores_uncommitted_main_changes` (untracked `dirty.txt` in the main repo; `baseline_cmds: ["test ! -f dirty.txt"]` passes).
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(run): run baseline in a clean worktree and stop on failure (H8)`.

### Task 5.4: Stable failure signatures (M6)

**Files:** Modify `verify.py`; Test `tests/test_verify.py`

**Interfaces:** `verify.failure_signature(failures: list[tuple[str, int, str]], worktree: Path) -> str` takes `(cmd, rc, output)` tuples. It normalizes output by replacing the worktree path with `<WT>`; `0x[0-9a-fA-F]+` with `<HEX>`; ISO-8601 timestamps with `<TS>`; and numbers followed by `s`/`ms`/` seconds` with `<DUR>`. It keeps the **last** 2000 chars per command and returns sha256[:16] of `cmd|rc|normalized`. `run_verify_cmds` uses it.

- [ ] **Step 1:** Tests: two different unittest failures → different signatures; the same failure with `Ran 1 test in 0.001s` vs `0.004s` → equal; the same failure in two different worktree paths → equal.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(verify): normalize failure signatures (M6)`.

### Task 5.5: CLI gate tightening (m1, m2, m3, m10)

**Files:** Modify `cli.py`, `dispatch.py`, `tasks.py`, `agents.py`; Test `tests/test_cli.py`

**Interfaces:**
- `retry` is allowed only from `CHANGES_REQUIRED, NEEDS_HUMAN, NEEDS_REVIEW, FAILED`; otherwise rc 1 `cannot retry task in status <S>`.
- Per-task `verify_timeout_seconds` (default 180) and doc-level `final_verify_timeout_seconds` (default 600), validated as positive ints and used by `run_verify_cmds` / merge.
- The OpenCode `--standalone` fallback gets `max(30, oc_timeout - elapsed)` seconds.
- `--skip-review`: risk `low` → `APPROVED`, otherwise `AWAITING_APPROVAL`; `task.review = {"skipped": true}`; emit `REVIEW_SKIPPED`.

- [ ] **Step 1:** Tests: `test_retry_refuses_integrated`, `test_verify_timeout_respected` (`verify_timeout_seconds: 1`, cmd `sleep 3` → fails with `TIMEOUT after 1s`), `test_skip_review_medium_risk_awaits_approval`, `test_invalid_timeout_rejected_by_validate`.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS (Phase 0 tests using `--skip-review` default to `risk: low`, so they must still reach `APPROVED`).
- [ ] **Step 5:** Commit `fix(cli): tighten retry and skip-review; configurable timeouts (m1 m2 m3 m10)`.

**Phase 5 gate:** every path that sets `APPROVED` (normal, race, skip-review, approve) is covered by a test.

---

## Phase 6 — Agent containment and model routing

### Task 6.1: Main-repo tamper detection (H6)

**Files:** Modify `gitops.py`, `dispatch.py`; Test `tests/test_dispatch.py`

**Interfaces:** `gitops.main_repo_fingerprint(repo: Path) -> tuple[str, list[str]]` returns `(HEAD sha, sorted porcelain entries excluding .swarm/)`. It's taken before and after each agent run. If it differs: task `NEEDS_HUMAN`, emit `MAIN_REPO_MODIFIED(task_id, paths)`, and feedback `main repository changed during this attempt (by the agent or by you): <paths>` (Review Focus 1).

- [ ] **Step 1:** Tests: `test_agent_writing_main_repo_is_flagged` (stub `write_abs` into the main repo → `NEEDS_HUMAN`, the path is listed in feedback); `test_clean_attempt_not_flagged`.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `feat(dispatch): flag attempts that modify the main repository (H6)`.

### Task 6.2: LiteLLM routing and rate limits (M1, M2, M4)

**Files:** Modify `config/litellm.config.yaml`, `agents.py`, `review.py`, `src/nim_swarm/templates/opencode.json` (created in Task 7.4; until then the `cmd_init` dict); Test `tests/test_litellm_config.py`, `tests/test_dispatch.py`

**Interfaces / values:**
- Every deployment gets `rpm: 35` in `litellm_params` (the README states the per-account limit as 40).
- `router_settings.retry_policy.RateLimitErrorRetries: 0`.
- Fallbacks become exactly: `coder: [coder-alt]`, `coder-b: [coder-alt]`, `coder-alt: [coder-b]`, `reviewer: [reviewer-backup]`, `fast: [fast-backup]`. `architect` has **no** fallback.
- New alias `architect-b` (same model; `NVIDIA_SECONDARY_KEY` order 1, `NVIDIA_PRIMARY_KEY` order 2), also added to the OpenCode model list.
- `choose_model_for_attempt(task, lane_model, attempt)`: attempt 2 → `"architect"` if `lane_model == "coder"` else `"architect-b"`; attempt ≥3 → `"coder-alt"` (or `lane_model` if the previous attempt was `coder-alt`).
- `throttle_aggregate_rpm` is removed from agent launches and kept only in `call_litellm_json` (renamed `throttle_direct_calls`).

- [ ] **Step 1:** Tests: `test_every_deployment_has_rpm_at_most_40`, `test_no_fallback_to_same_underlying_model`, `test_architect_has_no_fallback`, `test_rate_limit_retries_zero`, `test_escalation_is_lane_aware` (table).
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Live check (needs the real keys; run by the user or with their OK): `sw proxy-stop; sw proxy-start; cs --smoke` → both requests `HTTP_STATUS:200`.
- [ ] **Step 6:** Commit `fix(routing): per-deployment rpm, no retry storms, no silent architect downgrade (M1 M2 M4)`.

### Task 6.3: `cs` subagent model (m21)

**Files:** Modify `bin/cswarm`; Test `tests/test_scripts.py`

- [ ] **Step 1:** Test `test_cswarm_does_not_force_subagent_model`: `bin/cswarm` does not contain `CLAUDE_CODE_SUBAGENT_MODEL`.
- [ ] **Step 2:** FAIL → **Step 3:** remove the export (each agent file declares its own `model:`) and update the launch banner. **Step 4:** PASS.
- [ ] **Step 5:** Live check (user): run `cs`, ask it to use the `nim-reviewer` agent, then `grep -c '"model": "reviewer"' ~/.config/nim-swarm/proxy_4000.log` (or the systemd journal) increases.
- [ ] **Step 6:** Commit `fix(cs): let agent files choose their own models (m21)`.

**Phase 6 gate:** full suite green; Task 6.2 Step 5 smoke result recorded in the PR description.

---

## Phase 7 — Operations and polish

### Task 7.1: Launcher script fixes (m11–m15, m17)

**Files:** Modify `bin/swarm`, `bin/cswarm`; Test `tests/test_scripts.py`

**Values:**
- `stop_proxy` kills only if `/proc/$pid/cmdline` contains `litellm`; otherwise prints `PID <n> is not a LiteLLM process; removing stale PID file`.
- `pick_python` prints `ERROR: need python3 with PyYAML (pip install pyyaml) or litellm on PATH` and exits 1.
- Service check: `pgrep -f '^[^ ]*opencode service'`.
- Smoke test headers via `-H @<(printf 'x-api-key: %s\n' "$LITELLM_MASTER_KEY")` (same for Authorization).
- Menu text uses `$HOME/.agents/`.
- Proxy log: append (`>>`) with a `=== start <date> ===` line; if over 5 MB, rotate to `.log.1` first.

- [ ] **Step 1:** Tests (`HOME=<tmp>`, `SWARM_PROXY_PORT=<free port>`): `test_stop_proxy_ignores_foreign_pid` (PID file → a `sleep 60` process; after `swarm proxy-stop` the sleep is alive and the message matches); `test_no_hardcoded_home_paths` (`git grep -n /home/` finds nothing outside `docs/`); `test_master_key_not_in_curl_argv` (the cswarm source has no `x-api-key: ${`); `test_scripts_parse` (`bash -n`).
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(scripts): safer proxy stop, clearer errors, no key in argv (m11-m15, m17)`.

### Task 7.2: Installer and uninstaller (m16)

**Files:** Modify `install.sh`, `systemd/nim-swarm-proxy.service.template` (port placeholder `__PORT__`); Create `uninstall.sh`; Test `tests/test_install.py`

**Behaviour:**
- Checks `git`, `python3` + `import yaml`, `litellm`, and `opencode` (`claude` optional, warning only). Missing required tool → rc 1 with a list.
- `config.yaml`: if it exists and differs, write `config.yaml.new` and print a warning; never overwrite.
- Installs the package dir (replacing the old copy); `--dev` symlinks `~/.local/share/nim-swarm/nim_swarm` to the repo's `src/nim_swarm` instead.
- `--with-systemd`: renders the template (`__LITELLM_BIN__` → resolved litellm path, `__PORT__` → `${SWARM_PROXY_PORT:-4000}`) into `~/.config/systemd/user/nim-swarm-proxy.service` and prints the `systemctl --user enable --now` command (doesn't run it).
- `uninstall.sh` removes everything `install.sh` created except `keys.env`, `config.yaml`, and `config.yaml.new`.

- [ ] **Step 1:** Tests (`HOME=<tmp>`, stub `litellm`/`opencode` on PATH): `test_install_creates_files`, `test_reinstall_preserves_edited_config` (`.new` created, original unchanged), `test_install_fails_without_litellm` (PATH without the stub → rc 1), `test_systemd_render_has_no_placeholders`, `test_uninstall_keeps_keys`.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `fix(install): dependency checks, config preservation, systemd render, uninstall (m16)`.

### Task 7.3: Diagnostics and portability (m6, m7, m8, m9)

**Files:** Modify `cli.py`, `dashboard/server.py`, `dashboard/index.html`, `common.py`; Test `tests/test_cli.py`, `tests/test_dashboard.py`

**Interfaces:**
- `common.tail_lines(path: Path, n: int, max_bytes: int = 262144) -> list[str]` reads from the end. Used for events, metrics and agent logs in `/api/state`.
- Proxy health is cached for 10s in the UI server; the JS refresh interval is 3000 ms.
- `main()`: if `SWARM_DEBUG=1`, print the traceback after `SWARM ERROR:`. The UI handler appends tracebacks to `.swarm/ui.log`.
- Browser opening uses `webbrowser.open(url)` instead of `xdg-open`.
- m9: apply decision D3 (default: keep the string splitting, add a one-line comment saying why).

- [ ] **Step 1:** Tests: `test_tail_lines_large_file` (10 MB file → last 5 lines correct, < 0.2s), `test_debug_env_prints_traceback` (`validate` with no tasks.yaml and `SWARM_DEBUG=1` → stderr contains `Traceback`).
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `chore: tail-read logs, debug tracebacks, portable browser open (m6-m9)`.

### Task 7.4: Single-source OpenCode config and skill scanning (m18, m4)

**Files:** Create `src/nim_swarm/templates/opencode.json`; Delete `opencode/opencode.example.json`; Modify `cli.py` (`cmd_init`), `skills.py`; Test `tests/test_cli.py`, `tests/test_skills.py`

**Interfaces:**
- `cmd_init` loads the template and replaces the `__PORT__` placeholder in `baseURL`. The template has no top-level `model` key, and includes `architect-b`.
- `scan_skills` tracks visited real paths (symlink loops end).
- `version_hash` = sha256 over the SKILL.md bytes plus, for up to 20 sorted resource files, `relpath + bytes`.
- The cap warning lists skills dropped from the final selection (requested or dependency).

- [ ] **Step 1:** Tests: `test_init_writes_template_with_port` (`SWARM_PROXY_PORT=4555` → `baseURL` contains `:4555`; models include `architect-b`); `test_symlink_loop_terminates` (a skill dir containing a symlink to its parent; scan completes in < 5s); `test_resource_change_changes_hash`; `test_cap_warning_includes_dependencies`.
- [ ] **Step 2:** FAIL → **Step 3:** implement → **Step 4:** full suite PASS.
- [ ] **Step 5:** Commit `refactor: single OpenCode template; robust skill scanning (m18, m4)`.

**Phase 7 gate:** full suite green; `bash install.sh --dev` with `HOME=<tmp>` then `sw --help`-style smoke via `PYTHONPATH=<tmp>/.local/share/nim-swarm python3 -m nim_swarm status` in a scratch repo → rc 0.

---

## Phase 8 — Documentation, release, and end-to-end verification

### Task 8.1: README, license, versions (m19, m24, m25, m26, M3, H6 wording)

**Files:** Rewrite `README.md`; Create `LICENSE` (decision D1); Modify `src/nim_swarm/__init__.py` (`__version__ = "1.6.0"`) and version strings in the menu/UI/`init` output; Modify `src/nim_swarm/templates/opencode.json` (context limits)

**README sections (each must exist):** What it is · Requirements, with tested versions (Python 3.10–3.14, OpenCode v2.4.5, LiteLLM `<litellm --version at execution time>`) · Install / `--dev` / `--with-systemd` / uninstall · Quickstart · Architecture diagram (dispatcher → worktrees → verify → review → integration) · `tasks.yaml` schema (every field, including the new timeouts and `review_max_diff_chars`) · Status lifecycle (all 9 statuses and transitions) · Write-scope glob semantics (segment-aware `*`, `**`) · What is and isn't enforced (agents have full shell access; main-repo tamper detection; no OS sandbox) · Accounts and fallbacks (M3), plus the D2 note · `main` is never updated, so merge `swarm/integration` yourself · Dashboard security model (loopback, token) · Troubleshooting (`SWARM_DEBUG=1`, `.swarm/ui.log`, `sw merge --rebuild`, stale worktrees).

- [ ] **Step 1:** m19 (manual research): for each model in the template, look up the context window on its NVIDIA model card (build.nvidia.com) and set `limit.context` to that value; list the sources in the commit message. If a model card can't be found, keep the value and add it to the README's "unverified" list.
- [ ] **Step 2:** Write the README and LICENSE; bump versions.
- [ ] **Step 3:** Verify: `grep -c '^## ' README.md` ≥ 12; `grep -rn '1\.5' src bin install.sh` → only intentional mentions; full suite PASS.
- [ ] **Step 4:** Commit `docs: full README, license, version 1.6.0 (m19 m24 m25 m26)`.

### Task 8.2: End-to-end acceptance (manual, real stack)

No new files. Run in a scratch repo with the real proxy and keys (user present or with their OK).

- [ ] **Step 1:** `bash install.sh --dev` → rc 0; `cs --smoke` → two `HTTP_STATUS:200`.
- [ ] **Step 2:** In `/tmp/swarm-acceptance` (git repo): `sw init`; write a 2-task `tasks.yaml` (independent `calc/add.py` and `calc/mul.py` with unittest verify cmds) plus a third task depending on both; `sw validate` → `VALIDATION OK`.
- [ ] **Step 3:** `sw run --max-workers 2` → all three reach `APPROVED` (or a documented `NEEDS_*` with a sensible reason); the dependent task's diff contains only its own files.
- [ ] **Step 4:** `sw merge` → `INTEGRATED`; add a fourth task, run, merge again → `swarm/integration` contains all four tasks' files.
- [ ] **Step 5:** `sw ui` → in the Browser pane: tabs render, Diff works, Stop during a run kills agents (`pgrep -f 'opencode run'` empty within 10s). From another origin (e.g. a `file://` page with a `fetch` to `/api/action`) → blocked.
- [ ] **Step 6:** Record the results in `docs/superpowers/plans/2026-12-08-acceptance-results.md` and commit `docs: record v1.6 acceptance run`.

### Task 8.3: Ship

- [ ] **Step 1:** Full suite 3× green locally.
- [ ] **Step 2:** With the user's OK: push `hardening/v1.6`, open a PR, and confirm CI is green on both Python versions (finishes m22).
- [ ] **Step 3:** Spec coverage check: every ID in the diagnosis has a commit referencing it or a "Not doing" entry (`git log --oneline main..hardening/v1.6` grep for each ID).

---

## Spec coverage map

| IDs | Task |
|---|---|
| C1, M10 | 2.1, 2.2 |
| C2 | 2.2 |
| C3 | 2.3 |
| C4, M9 | 3.2 |
| H1a, H1b | 2.4 |
| H2, M7, m5 | 4.1, 4.3 |
| H3 | 5.1 |
| H4 | 4.2 |
| H5 | 4.4 |
| H6 | 6.1, 8.1, Not doing |
| H7 | 2.5 |
| H8 | 5.3 |
| H9, m20 | 5.2 |
| M1, M2, M4 | 6.2 |
| M3 | 8.1, Not doing |
| M5 | 4.5 |
| M6 | 5.4 |
| M8 | 3.1, 3.3 |
| m1, m2, m3, m10 | 5.5 |
| m4, m18 | 7.4 |
| m6, m7, m8, m9 | 7.3 |
| m11–m15, m17 | 7.1 |
| m16 | 7.2 |
| m19, m24, m25, m26 | 8.1 |
| m21 | 6.3 |
| m22 | 0.1–0.3, 8.3 |
| m23 | 1.1 |

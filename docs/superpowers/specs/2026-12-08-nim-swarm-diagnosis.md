# nim-swarm v1.5 — Diagnosis (spec for the hardening plan)

Source: code review of commit `ed24d49` on 2026-12-08. ✅ = reproduced with a stub agent in a throwaway repo; 📖 = traced in code.
Every ID below must be resolved (fixed, or explicitly listed under "Not doing" in the plan).

## Critical
- **C1 ✅** Dependent tasks start from the run-start commit, so a task never sees its dependencies' code (`cmd_run` reads `base_commit` once, swarm.py:1348).
- **C2 ✅** `sw merge` deletes and recreates `swarm/integration` from HEAD each time but merges only `APPROVED` tasks; a second merge drops everything previously integrated (swarm.py:1552).
- **C3 ✅** Scope check runs before `verify_cmds`; afterwards `git add -A` commits everything, including out-of-scope files created by tests (swarm.py:712, 997).
- **C4 ✅** Dashboard `/api/action` accepts cross-origin `text/plain` POSTs (CSRF → approve/run/merge); `/api/state` accepts any Host (DNS rebinding).

## High
- **H1a ✅** `fnmatch` lets `*` cross `/`, but overlap detection doesn't account for it: `src/*.py` vs `src/foo/**` reported disjoint.
- **H1b ✅** Collision check includes `INTEGRATED` tasks, so follow-up tasks touching previously integrated files fail validation.
- **H2 ✅** A worktree directory missing on disk (reboot of /tmp) makes `git worktree add` fail; the exception kills the dispatcher, leaves the task `RUNNING`, burns an attempt. Generally, no exception handling inside `execute_single_task`.
- **H3 📖** Race mode: single passing candidate bypasses high-risk gate; two-passing path uses a judge without blocking/security review; `TimeoutExpired` uncaught; no attempts/metrics; leaked worktrees.
- **H4 📖** Worker threads mutate a shared `doc` without a lock while the other thread YAML-dumps it. Also cross-process lost update: `sw approve`/`retry` during a run are overwritten by the run's in-memory doc.
- **H5 📖** "Stop Active Run" terminates only the dispatcher; spawned `opencode` agents keep running; tasks stay `RUNNING`.
- **H6 📖** Workers are unsandboxed (`opencode run --auto`), scope check only inspects the worktree, master key is in worker env. README overclaims enforcement.
- **H7 📖** After a scope-violation reset, `commit_hash` is stale; `sw approve` accepts it, merge merges the (empty) branch and marks the task `INTEGRATED`.
- **H8 📖** Baseline runs in the live working tree (incl. uncommitted changes) and a failing baseline doesn't stop the run.
- **H9 📖** Reviewer input is silently truncated (diff 28k, SPEC 12k, CI 8k); worker SPEC silently cut at 10k.

## Medium
- **M1 📖** RPM throttle counts one request per agent run (agents make many calls) — effectively decorative.
- **M2 📖** Retries × alias fallbacks × deployments multiply upstream calls under 429s.
- **M3 📖** Account A/B lane separation leaks via fallbacks (undocumented).
- **M4 📖** `architect` falls back to `coder` (escalation can silently downgrade); metrics record alias, not actual model; both lanes escalate onto Account A.
- **M5 📖** Wave scheduling: a lane idles until both tasks in the wave finish.
- **M6 ✅/📖** Failure signature hashes the first 400 chars per command: can collide (header-only) or never match (timings).
- **M7 📖** Crash recovery doesn't prune worktrees or refund the crashed attempt.
- **M8 📖** Dashboard `esc()` doesn't escape quotes; task IDs are injected into inline `onclick` handlers.
- **M9 📖** Dashboard `pair` action uses a 30s blocking call (uncaught timeout); malformed POST body crashes the handler.
- **M10 📖** Integration base = whatever branch is checked out; a merge conflict aborts with no per-task status.

## Minor
- **m1** `sw retry` allowed from any status (incl. `INTEGRATED`).
- **m2** Verify timeouts hardcoded (180s task, 240s merge).
- **m3** OpenCode `--standalone` fallback restarts the full time budget.
- **m4** Skill scan: symlink loops never terminate; hash ignores resource files; cap warning ignores dependencies.
- **m5** Worktrees in shared `/tmp/nim-swarm-wt` (multi-user squatting; wiped on reboot).
- **m6** Dashboard re-reads whole JSONL logs and runs git/proxy checks every 1.5s.
- **m7** Broad `except Exception` hides errors; no traceback option.
- **m8** `xdg-open` only (no macOS); platform not documented.
- **m9** `H_PROTO = "http" + "://"` string-splitting obscures code.
- **m10** `--skip-review` auto-approves medium-risk work silently.
- **m11** `stop_proxy` kills the PID file's PID without checking it's LiteLLM.
- **m12** `pick_python` exits silently under `set -e` when litellm is missing.
- **m13** `pgrep -f 'opencode.*service'` can match unrelated processes.
- **m14** `cs --smoke` puts the master key in curl argv (visible in `ps`).
- **m15** Menu hardcodes `/home/atsushi/.agents/`.
- **m16** `install.sh`: no dependency checks; overwrites `config.yaml`; systemd template never rendered; `opencode.example.json` unused; copies instead of tracking repo; no uninstall.
- **m17** Proxy log overwritten on each start.
- **m18** OpenCode config duplicated (`opencode.example.json` vs `cmd_init`); example's top-level `model` references an undefined provider.
- **m19** All models declared with 1,000,000-token context (unverified).
- **m20** `drop_params` may drop `response_format`; reviewer failure message doesn't say why.
- **m21** `CLAUDE_CODE_SUBAGENT_MODEL=coder-b` may override per-agent `model:` (a `_FORCE` variant exists, so probably not — unverified).
- **m22** No tests, CI, or lint.
- **m23** Single 2,190-line file with 260 lines of inline HTML/JS.
- **m24** README is 20 lines: no architecture, schema, lifecycle, troubleshooting; doesn't say `main` is never updated.
- **m25** No LICENSE, requirements file, or tested tool versions.
- **m26** Dual-account use to avoid a per-account RPM quota may violate NVIDIA API terms.

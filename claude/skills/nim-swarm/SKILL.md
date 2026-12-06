---
name: nim-swarm
description: Orchestrate dual-account NVIDIA NIM parallel worktree workers with lazy skill loading (sw skills), deterministic CI, independent review, and final acceptance verification.
---
Execute this dual-account workflow for the user's goal:

1. **Discover & Plan:**
   - Inspect the repo (delegate fast scanning to `nim-explore`).
   - If using the deterministic `sw` dispatcher, run `sw init` (if needed) and `sw skills` to view the compact skill catalog from `~/.agents/`.
   - Freeze `SPEC.md` and `tasks.yaml` with disjoint `write_scope`, per-task `skills` (0-3), `risk` (`low|medium|high`), `verify_cmds`, and project-wide `final_verify_cmds`. Do not artificially split strictly sequential work.

2. **Execute (Max 2 Parallel Workers):**
   - Preferred for multi-module work: run `sw validate`, `sw run --max-workers 2`, and `sw merge` via Bash (enforces write-scope, automatic escalation on retry, event logging, independent review, and final acceptance).
   - Or dispatch directly via Claude subagents: `nim-worker-a` (Account A, isolated worktree) and `nim-worker-b` (Account B, isolated worktree), followed by read-only `nim-reviewer`.

3. **Verify Deliverable:**
   - Never report completion until deterministic verification and `final_verify_cmds` pass. Report verified test output separately from any `AWAITING_APPROVAL`, `NEEDS_REVIEW`, or `NEEDS_HUMAN` items.

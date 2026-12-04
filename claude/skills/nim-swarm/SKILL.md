---
name: nim-swarm
description: Orchestrate dual-account NVIDIA NIM parallel worktree workers (nim-worker-a on Account A, nim-worker-b on Account B) with independent nim-reviewer verification. Ideal inside /goal and /loop sessions.
---
Execute this dual-account multi-agent workflow for the user's request:

1. **Plan & Split (Disjoint File Ownership):**
   - Inspect the repo (delegate quick discovery to `nim-explore` if needed).
   - For complex or multi-module tasks, use `nim-architect` or write `SPEC.md` + a task breakdown where parallel tasks own completely disjoint files.

2. **Parallel Isolated Execution (Max 2 Concurrent Workers):**
   - Dispatch independent tasks in parallel: send one to `nim-worker-a` (Account A, isolated worktree) and the other to `nim-worker-b` (Account B, isolated worktree).
   - Never run more than 2 heavy coding subagents at once so both NVIDIA NIM accounts stay comfortably below 40 RPM.

3. **Deterministic Verification + Cross-Family Review:**
   - Run the project's test/lint suite on each worker's changes.
   - Delegate final diff auditing to `nim-reviewer` (read-only, Step 5 Preview). Do not self-approve changes with blocking defects.

4. **Safe Integration:**
   - Merge verified worktree branches into an integration branch (or current working branch only if the user explicitly asked) and re-run the full test suite.
   - Note: If the repo already has `tasks.yaml`, you may also invoke `sw validate`, `sw run`, and `sw merge` directly via Bash to use the deterministic Python dispatcher.

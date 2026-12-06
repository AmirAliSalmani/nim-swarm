# nim-swarm (Lean Reliable v1.5)

Skill-aware, contract-driven local multi-agent coding system for **OpenCode v2**, **Claude Code**, **LiteLLM Proxy**, and **NVIDIA NIM** using dual-account routing, isolated Git worktrees, deterministic CI gates, and fail-closed cross-family code review.

## What's in v1.5
- **Skill Registry & 3-Level Lazy Loader (`sw skills`):** Indexes `~/.agents/` (plus `~/.claude/skills` and `~/.config/opencode/skills`) into metadata-only `.swarm/skills_catalog.json` and injects only per-task assigned skills into each worker.
- **Dual-Account Parallel Lanes:** Worker A (`coder`, Inkling 2 Small on Account A) + Worker B (`coder-b`, Inkling 2 Small on Account B) with automatic retry escalation (`architect` -> `coder-alt`).
- **Append-Only Event Log & Controls:** `.swarm/events.jsonl`, Pause/Resume (`sw pause` / `sw resume`), high-risk human approval gates (`sw approve <ID>`), and project-wide `final_verify_cmds` on `sw merge`.
- **Project Control Center (`sw ui` on `127.0.0.1:4099`):** Task DAG, Live Workers, clickable Git Diff Viewer, Event Log, and Skill/Model effectiveness metrics.
- **Claude Code Mode (`cs`):** Reuses the same LiteLLM proxy with worktree subagents (`nim-worker-a`, `nim-worker-b`) and `reviewer` `/goal` evaluation without modifying normal `claude` or normal `opencode`.

## Quickstart

    ./install.sh
    # Add NVIDIA_PRIMARY_KEY, NVIDIA_SECONDARY_KEY, and LITELLM_MASTER_KEY to ~/.config/nim-swarm/keys.env
    sw            # Interactive menu (OpenCode / Project Control Center)
    sw ui         # Live Project Control Center on 127.0.0.1:4099
    sw skills     # Index & inspect installed skills
    cs --smoke    # Verify Claude Code /v1/messages routing
    cs            # Launch Claude Code on NIM Swarm for /goal & /loop

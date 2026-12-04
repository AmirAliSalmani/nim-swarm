# nim-swarm (Lean Reliable v1)

Contract-driven, local multi-agent coding workflow for **OpenCode v2**, **Claude Code**, **LiteLLM Proxy**, and **NVIDIA NIM** using dual-account routing, isolated Git worktrees, deterministic CI gates, and fail-closed cross-family code review.

## Quickstart

    ./install.sh
    # Add your NVIDIA NIM keys and LITELLM_MASTER_KEY to ~/.config/nim-swarm/keys.env

## OpenCode Mode (`sw`)

    sw            # Start proxy + interactive menu / OpenCode Swarm agent
    sw ui         # Live web dashboard (127.0.0.1:4099)
    sw run        # Parallel workers (Account A + Account B) + CI + review
    sw merge      # Integrate APPROVED branches into swarm/integration

## Claude Code Mode (`cs`) — Built for `/goal` & `/loop`

    cs --smoke    # Verify Anthropic /v1/messages -> LiteLLM -> NVIDIA NIM
    cs            # Launch Claude Code on NIM Swarm (coder main, reviewer /goal eval)
    cs --architect --permission-mode auto

Includes worktree-isolated subagents (`nim-worker-a`, `nim-worker-b`), read-only `nim-reviewer`, `nim-architect`, `nim-explore`, and the `/nim-swarm` skill without modifying your normal `claude` login.

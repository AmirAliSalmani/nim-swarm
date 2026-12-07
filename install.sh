#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$HOME/.config/nim-swarm" "$HOME/.local/share/nim-swarm" "$HOME/.local/bin" \
         "$HOME/.config/opencode/agents" "$HOME/.config/opencode/commands" \
         "$HOME/.claude/agents" "$HOME/.claude/skills/nim-swarm"

# OpenCode NIM Swarm
[[ -f "$ROOT/bin/swarm" ]] && cp "$ROOT/bin/swarm" "$HOME/.local/bin/swarm" && chmod +x "$HOME/.local/bin/swarm" && ln -sf "$HOME/.local/bin/swarm" "$HOME/.local/bin/sw"
if [[ -d "$ROOT/src/nim_swarm" ]]; then
  rm -rf "$HOME/.local/share/nim-swarm/nim_swarm" "$HOME/.local/share/nim-swarm/swarm.py"
  cp -r "$ROOT/src/nim_swarm" "$HOME/.local/share/nim-swarm/nim_swarm"
fi
[[ -f "$ROOT/config/litellm.config.yaml" ]] && cp "$ROOT/config/litellm.config.yaml" "$HOME/.config/nim-swarm/config.yaml"
[[ -f "$ROOT/opencode/agents/swarm.md" ]] && cp "$ROOT/opencode/agents/swarm.md" "$HOME/.config/opencode/agents/swarm.md"
[[ -f "$ROOT/opencode/commands/swarm.md" ]] && cp "$ROOT/opencode/commands/swarm.md" "$HOME/.config/opencode/commands/swarm.md"

# Claude Code NIM Swarm
if [[ -f "$ROOT/bin/cswarm" ]]; then
  cp "$ROOT/bin/cswarm" "$HOME/.local/bin/cswarm"
  chmod +x "$HOME/.local/bin/cswarm"
  ln -sf "$HOME/.local/bin/cswarm" "$HOME/.local/bin/cs"
fi
if [[ -d "$ROOT/claude/agents" ]]; then
  cp "$ROOT/claude/agents/"*.md "$HOME/.claude/agents/"
fi
if [[ -f "$ROOT/claude/skills/nim-swarm/SKILL.md" ]]; then
  cp "$ROOT/claude/skills/nim-swarm/SKILL.md" "$HOME/.claude/skills/nim-swarm/SKILL.md"
fi

if [[ ! -f "$HOME/.config/nim-swarm/keys.env" ]]; then
  cp "$ROOT/config/keys.env.example" "$HOME/.config/nim-swarm/keys.env"
  chmod 600 "$HOME/.config/nim-swarm/keys.env"
  echo "Created ~/.config/nim-swarm/keys.env — fill in your API keys before starting."
fi

echo "Installed nim-swarm for OpenCode ('sw') and Claude Code ('cs')."

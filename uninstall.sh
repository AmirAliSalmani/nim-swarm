#!/usr/bin/env bash
# Remove what install.sh created. Keeps keys.env, config.yaml and config.yaml.new.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="$HOME/.config/nim-swarm"
BIN="$HOME/.local/bin"

unit="$HOME/.config/systemd/user/nim-swarm-proxy.service"
if [[ -f "$unit" ]]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now nim-swarm-proxy >/dev/null 2>&1 || true
  fi
  rm -f "$unit"
fi

rm -f "$BIN/swarm" "$BIN/sw" "$BIN/cswarm" "$BIN/cs"
rm -rf "$HOME/.local/share/nim-swarm"
rm -f "$HOME/.config/opencode/agents/swarm.md" "$HOME/.config/opencode/commands/swarm.md"
for f in "$ROOT/claude/agents/"*.md; do
  rm -f "$HOME/.claude/agents/$(basename "$f")"
done
rm -rf "$HOME/.claude/skills/nim-swarm"

echo "Uninstalled nim-swarm. Kept: $CONF/keys.env, config.yaml (and config.yaml.new if present)."

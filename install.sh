#!/usr/bin/env bash
# Install nim-swarm for OpenCode ('sw') and Claude Code ('cs') into $HOME.
#   --dev           symlink the package to this checkout instead of copying it
#   --with-systemd  render a user unit for the LiteLLM proxy (does not enable it)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DEV=0
SYSTEMD=0
for arg in "$@"; do
  case "$arg" in
    --dev) DEV=1 ;;
    --with-systemd) SYSTEMD=1 ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

# --- dependency check (nothing is written before this passes) ---
missing=()
command -v git >/dev/null 2>&1 || missing+=("git")
if ! command -v python3 >/dev/null 2>&1; then
  missing+=("python3")
elif ! python3 -c "import yaml" 2>/dev/null; then
  missing+=("python3 module yaml (pip install pyyaml)")
fi
command -v litellm >/dev/null 2>&1 || missing+=("litellm (pip install 'litellm[proxy]')")
command -v opencode >/dev/null 2>&1 || missing+=("opencode")
if (( ${#missing[@]} )); then
  echo "ERROR: missing required tools:" >&2
  printf '  - %s\n' "${missing[@]}" >&2
  exit 1
fi
command -v claude >/dev/null 2>&1 || echo "WARNING: 'claude' not on PATH; 'cs' will not work until Claude Code is installed."

CONF="$HOME/.config/nim-swarm"
SHARE="$HOME/.local/share/nim-swarm"
BIN="$HOME/.local/bin"
mkdir -p "$CONF" "$SHARE" "$BIN" \
         "$HOME/.config/opencode/agents" "$HOME/.config/opencode/commands" \
         "$HOME/.claude/agents" "$HOME/.claude/skills/nim-swarm"

# --- package ---
rm -rf "$SHARE/nim_swarm" "$SHARE/swarm.py"
if (( DEV )); then
  ln -s "$ROOT/src/nim_swarm" "$SHARE/nim_swarm"
else
  cp -r "$ROOT/src/nim_swarm" "$SHARE/nim_swarm"
fi

# --- launchers ---
install -m 755 "$ROOT/bin/swarm" "$BIN/swarm"
ln -sf "$BIN/swarm" "$BIN/sw"
install -m 755 "$ROOT/bin/cswarm" "$BIN/cswarm"
ln -sf "$BIN/cswarm" "$BIN/cs"

# --- proxy config: never overwrite a user's edits ---
if [[ ! -f "$CONF/config.yaml" ]]; then
  cp "$ROOT/config/litellm.config.yaml" "$CONF/config.yaml"
elif ! cmp -s "$ROOT/config/litellm.config.yaml" "$CONF/config.yaml"; then
  cp "$ROOT/config/litellm.config.yaml" "$CONF/config.yaml.new"
  echo "WARNING: $CONF/config.yaml differs from this release; kept yours and wrote the new one to config.yaml.new — merge by hand."
fi
if [[ ! -f "$CONF/keys.env" ]]; then
  install -m 600 "$ROOT/config/keys.env.example" "$CONF/keys.env"
  echo "Created $CONF/keys.env — fill in your API keys before starting."
fi

# --- agent definitions ---
cp "$ROOT/opencode/agents/swarm.md" "$HOME/.config/opencode/agents/swarm.md"
cp "$ROOT/opencode/commands/swarm.md" "$HOME/.config/opencode/commands/swarm.md"
cp "$ROOT/claude/agents/"*.md "$HOME/.claude/agents/"
cp "$ROOT/claude/skills/nim-swarm/SKILL.md" "$HOME/.claude/skills/nim-swarm/SKILL.md"

# --- optional systemd user unit ---
if (( SYSTEMD )); then
  unit_dir="$HOME/.config/systemd/user"
  mkdir -p "$unit_dir"
  litellm_bin="$(readlink -f "$(command -v litellm)")"
  sed -e "s#__LITELLM_BIN__#${litellm_bin}#g" -e "s#__PORT__#${SWARM_PROXY_PORT:-4000}#g" \
    "$ROOT/systemd/nim-swarm-proxy.service.template" > "$unit_dir/nim-swarm-proxy.service"
  echo "Wrote $unit_dir/nim-swarm-proxy.service. Enable it with:"
  echo "  systemctl --user daemon-reload && systemctl --user enable --now nim-swarm-proxy"
fi

echo "Installed nim-swarm for OpenCode ('sw') and Claude Code ('cs')$( (( DEV )) && echo ' [dev: package symlinked to this checkout]')."

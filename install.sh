#!/bin/sh
# Idempotent macOS installer for Ghostty, tmux, zsh, tmux-game, and contextual-mem.

set -eu

REPO_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
GHOSTTY_APP_DIR="$HOME/Library/Application Support/com.mitchellh.ghostty"

link_file() {
  src="$1"
  dst="$2"
  mkdir -p "$(dirname -- "$dst")"
  if [ -e "$dst" ] && [ ! -L "$dst" ]; then
    mv "$dst" "${dst}.bak.$(date +%Y%m%d%H%M%S)"
  fi
  ln -sfn "$src" "$dst"
}

echo "Installing dotfiles from $REPO_DIR..."

# Ghostty
mkdir -p "$HOME/.config/ghostty" "$GHOSTTY_APP_DIR"
link_file "$REPO_DIR/ghostty/config.ghostty" "$GHOSTTY_APP_DIR/config.ghostty"
link_file "$REPO_DIR/ghostty/rainforest.jpg" "$HOME/.config/ghostty/rainforest.jpg"

# tmux
link_file "$REPO_DIR/tmux/.tmux.conf" "$HOME/.tmux.conf"
mkdir -p "$HOME/.config/tmux"
for f in "$REPO_DIR/tmux/scripts/"*; do
  [ -f "$f" ] || continue
  link_file "$f" "$HOME/.config/tmux/$(basename -- "$f")"
done

# zsh
link_file "$REPO_DIR/zsh/.zshrc" "$HOME/.zshrc"
link_file "$REPO_DIR/zsh/.zprofile" "$HOME/.zprofile"

# Local binaries
mkdir -p "$HOME/.local/bin"
link_file "$REPO_DIR/bin/tmux-game" "$HOME/.local/bin/tmux-game"

# contextual-mem (code only; local SQLite DB stays untouched in ~/.local/share/contextual-mem)
mkdir -p "$HOME/.local/share/contextual-mem"
for f in store.py mcp_server.py hooks.py; do
  link_file "$REPO_DIR/utilities/contextual-mem/$f" "$HOME/.local/share/contextual-mem/$f"
done

echo "Done. Optional: run 'brew bundle --file=\"$REPO_DIR/Brewfile\"' to install CLI utilities."

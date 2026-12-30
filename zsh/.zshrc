export PATH="$HOME/.local/bin:$PATH"
alias gyolo='agy --dangerously-skip-permissions'

# Fast fuzzy search (Ctrl+R history, Ctrl+T files) & smart directory jumping (`z`)
if [[ -o interactive ]]; then
  if command -v fd >/dev/null 2>&1; then
    export FZF_DEFAULT_COMMAND='fd --type f --strip-cwd-prefix --hidden --follow --exclude .git'
    export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
  fi
  command -v fzf >/dev/null 2>&1 && source <(fzf --zsh)
  command -v zoxide >/dev/null 2>&1 && eval "$(zoxide init zsh)"
fi

# Single-session tmux workflow:
# - Bare `tmux`: auto-attaches if running, or auto-restores last saved session if tmux exited/rebooted.
# - `tmux-new [name]`: explicitly starts a brand-new separate session.
# - `tmux <args>`: passes straight through to real tmux (saving first before kill-server).
tmux() {
  if (( $# == 0 )); then
    if [[ -n "$TMUX" ]]; then
      command tmux
      return $?
    fi
    if command tmux list-sessions >/dev/null 2>&1; then
      command tmux attach-session
      return $?
    fi
    local target=""
    if [[ -x "$HOME/.config/tmux/session-state.py" ]]; then
      local cols lines
      cols=$(tput cols 2>/dev/null || echo 120)
      lines=$(tput lines 2>/dev/null || echo 40)
      target=$("$HOME/.config/tmux/session-state.py" restore --quiet --print-target --width "$cols" --height "$lines" 2>/dev/null || true)
    fi
    if [[ -n "$target" ]] && command tmux has-session -t "$target" 2>/dev/null; then
      command tmux attach-session -t "$target"
    elif command tmux list-sessions >/dev/null 2>&1; then
      command tmux attach-session
    else
      command tmux new-session
    fi
    return $?
  fi

  if [[ "$1" == "kill-server" || "$1" == "kill-svr" ]] && [[ -x "$HOME/.config/tmux/session-state.py" ]]; then
    if command tmux list-sessions >/dev/null 2>&1; then
      "$HOME/.config/tmux/session-state.py" save --quiet >/dev/null 2>&1 || true
    fi
  fi

  command tmux "$@"
}

tmux-new() {
  if [[ -n "$TMUX" ]]; then
    if (( $# > 0 )); then
      local name="$1"; shift
      command tmux new-session -d -s "$name" "$@" && command tmux switch-client -t "$name"
    else
      local sid
      sid=$(command tmux new-session -d -P -F '#{session_name}') && command tmux switch-client -t "$sid"
    fi
  else
    if (( $# > 0 )); then
      local name="$1"; shift
      command tmux new-session -s "$name" "$@"
    else
      command tmux new-session
    fi
  fi
}

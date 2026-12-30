#!/bin/sh
# Ultra-lightweight periodic auto-save tick (~1ms when skipped) called from tmux status-right.
# Prints nothing so the status bar is visually unchanged.
# Triggers a detached background save if >= TMUX_AUTOSAVE_INTERVAL seconds (default 60s / 1m) elapsed.

state_dir="${TMUX_STATE_DIR:-$HOME/.local/share/tmux/state}"
interval="${TMUX_AUTOSAVE_INTERVAL:-60}"
ts_file="$state_dir/.last_save_ts"

now=$(date +%s)
last=0
if [ -r "$ts_file" ]; then
  read -r last < "$ts_file" 2>/dev/null || last=0
fi

case "$last" in
  ''|*[!0-9]*) last=0 ;;
esac

if [ $((now - last)) -ge "$interval" ]; then
  nohup "$HOME/.config/tmux/session-state.py" save --auto --debounce "$interval" </dev/null >/dev/null 2>&1 &
fi
exit 0

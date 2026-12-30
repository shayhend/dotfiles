#!/bin/sh
# Copy the active Gemini (Antigravity CLI / agy) conversation ID in the given tmux pane.
# Runs in ~10-15ms with POSIX tools only (no Python/SQLite overhead).

set -eu

pane_tty="${1:-}"
pane_id="${2:-}"

[ -z "$pane_tty" ] && exit 1

tty_name="${pane_tty#/dev/}"

pids=$(ps -t "$tty_name" -o pid=,comm= 2>/dev/null | awk '
  {
    cmd = $2
    for (i = 3; i <= NF; i++) cmd = cmd " " $i
    if (cmd ~ /(^|\/)agy$/) out = out (out ? "," : "") $1
  }
  END { print out }
')

if [ -z "$pids" ]; then
  tmux display-message -t "$pane_id" "No active Gemini (agy) session in this pane"
  exit 0
fi

# Prefer presence/*.lock (always reflects the active conversation); fall back to conversations/*.db.
candidates=$(lsof -n -P -p "$pids" -Fn 2>/dev/null | awk '
  /^n\/.*\/\.gemini\/antigravity-cli\/presence\/[0-9a-f-]{36}\.lock$/ {
    p = substr($0, 2); if (!seen_l[p]++) locks[++nl] = p
  }
  /^n\/.*\/\.gemini\/antigravity-cli\/conversations\/[0-9a-f-]{36}\.db$/ {
    p = substr($0, 2); if (!seen_d[p]++) dbs[++nd] = p
  }
  END {
    if (nl > 0) { for (i = 1; i <= nl; i++) print locks[i] }
    else        { for (i = 1; i <= nd; i++) print dbs[i] }
  }
')

target=""
if [ -n "$candidates" ]; then
  newest=""
  OLD_IFS="$IFS"
  IFS='
'
  for f in $candidates; do
    if [ -z "$newest" ] || [ "$f" -nt "$newest" ]; then
      newest="$f"
    fi
  done
  IFS="$OLD_IFS"
  target="$newest"
fi

base="${target##*/}"
sid="${base%.*}"

case "$sid" in
  [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
  *) sid="" ;;
esac

if [ -z "$sid" ]; then
  tmux display-message -t "$pane_id" "No active Gemini (agy) session ID found"
  exit 0
fi

printf '%s' "$sid" | /usr/bin/pbcopy
tmux set-buffer -- "$sid"
tmux display-message -t "$pane_id" "Copied Gemini session ID: $sid"

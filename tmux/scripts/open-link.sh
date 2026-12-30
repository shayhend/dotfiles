#!/bin/sh
# Open an http(s) or file:// URL clicked in a tmux pane (OSC 8 hyperlink or plain-text URL).
# Usage:
#   open-link.sh --url  <hyperlink>
#   open-link.sh --line <pane_id> <mouse_x> <mouse_y> <scroll_pos> <mouse_line>
# Invoked only when the clicked line or OSC 8 hyperlink contains http(s):// or file://.

set -eu

open_cmd="${TMUX_OPEN_CMD:-/usr/bin/open}"

url_decode() {
  RAW="$1" awk '
    BEGIN {
      s = ENVIRON["RAW"]
      out = ""
      n = length(s)
      for (i = 1; i <= n; i++) {
        c = substr(s, i, 1)
        if (c == "%" && i + 2 <= n) {
          hex = substr(s, i + 1, 2)
          if (hex ~ /^[0-9A-Fa-f]{2}$/) {
            v = 0
            for (j = 1; j <= 2; j++) {
              d = index("0123456789abcdef", tolower(substr(hex, j, 1))) - 1
              v = v * 16 + d
            }
            out = out sprintf("%c", v)
            i += 2
            continue
          }
        }
        out = out c
      }
      printf "%s", out
    }
  '
}

validate_and_open() {
  candidate="$1"
  case "$candidate" in
    http://*|https://*)
      case "$candidate" in
        *[[:space:]]*) return 1 ;;
      esac
      exec "$open_cmd" -- "$candidate"
      ;;
    file://*)
      path="${candidate#file://localhost}"
      path="${path#file://}"
      path="${path%%#*}"
      path="${path%%\?*}"
      path="$(url_decode "$path")"
      case "$path" in
        /*)
          [ -e "$path" ] || return 1
          "$open_cmd" -- "$path" 2>/dev/null || "$open_cmd" -t -- "$path"
          return 0
          ;;
      esac
      ;;
  esac
  return 1
}

# Shared awk helper: trims trailing punctuation while keeping balanced (), [], {}.
AWK_TRIM='
function trim_url(u,    last, opens, closes, i, ch, open_ch) {
  while (length(u) > 0) {
    last = substr(u, length(u), 1)
    if (last ~ /[.,;:!?\x27"`>]/) {
      u = substr(u, 1, length(u) - 1)
    } else if (last == ")" || last == "]" || last == "}") {
      open_ch = (last == ")" ? "(" : (last == "]" ? "[" : "{"))
      opens = 0; closes = 0
      for (i = 1; i <= length(u); i++) {
        ch = substr(u, i, 1)
        if (ch == open_ch) opens++
        else if (ch == last) closes++
      }
      if (closes > opens) u = substr(u, 1, length(u) - 1)
      else break
    } else {
      break
    }
  }
  return u
}
'

mode="${1:-}"

if [ "$mode" = "--url" ]; then
  [ $# -ge 2 ] && validate_and_open "$2" || true
  exit 0
fi

if [ "$mode" != "--line" ] || [ $# -lt 6 ]; then
  exit 0
fi

pane_id="$2"
mouse_x="$3"
mouse_y="$4"
scroll_pos="${5:-0}"
shift 5
mouse_line="$*"

[ -z "$mouse_line" ] && exit 0

# Pass mouse_line via environment (never awk -v) so backslashes aren't interpreted.
result=$(MOUSE_LINE="$mouse_line" MOUSE_X="$mouse_x" awk "$AWK_TRIM"'
  BEGIN {
    line = ENVIRON["MOUSE_LINE"]
    mx = ENVIRON["MOUSE_X"] + 0
    offset = 0
    rest = line
    while (match(rest, /(https?|file):\/\/[^[:space:]<>"]+/)) {
      start0 = offset + RSTART - 1
      raw = substr(rest, RSTART, RLENGTH)
      clean = trim_url(raw)
      if (mx >= start0 && mx < start0 + length(clean)) {
        print clean
        if (start0 + length(raw) == length(line)) print "__WRAPPED__"
        exit 0
      }
      step = RSTART + RLENGTH - 1
      offset += step
      rest = substr(rest, step + 1)
    }
  }
')

[ -z "$result" ] && exit 0

url="${result%%
*}"

# If the match reached the right edge of the line, join wrapped continuation lines starting at the clicked row.
case "$result" in
  *"
__WRAPPED__")
    case "$mouse_y" in ''|*[!0-9]*) mouse_y=0 ;; esac
    case "$scroll_pos" in ''|*[!0-9]*) scroll_pos=0 ;; esac
    start_row=$((mouse_y - scroll_pos))
    end_row=$((start_row + 4))
    full_url=$(tmux capture-pane -pJ -t "$pane_id" -S "$start_row" -E "$end_row" 2>/dev/null \
      | NEEDLE="$url" awk "$AWK_TRIM"'
          BEGIN { needle = ENVIRON["NEEDLE"] }
          {
            pos = index($0, needle)
            if (pos > 0) {
              tail = substr($0, pos)
              if (match(tail, /^(https?|file):\/\/[^[:space:]<>"]+/)) {
                print trim_url(substr(tail, RSTART, RLENGTH))
                exit 0
              }
            }
          }
        ')
    [ -n "$full_url" ] && url="$full_url"
    ;;
esac

validate_and_open "$url" || true

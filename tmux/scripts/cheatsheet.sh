#!/bin/sh
# Quick reference popup triggered by Option+? (M-?) in tmux.
cat <<'EOF'

  Ghostty + tmux + Gemini Shortcuts  (Option = Alt on Mac)
  ─────────────────────────────────────────────────────────
  Tabs (Windows)
    Option + T        New tab (keeps current folder)
    Option + R        Rename tab (blank = auto)
    Option + P / N    Previous / Next tab
    Option + 1..9     Jump directly to tab 1-9

  Panes (Splits)
    Option + Q        Smart split (auto horizontal/vertical)
    Option + O        Magnify / un-magnify current pane
    Option + E        Rename pane (blank = auto)
    Ctrl + D          Close current shell pane

  Gemini & Sessions
    Option + G        Start Gemini (agy YOLO mode)
    Option + C        Copy current Gemini session ID
    Cmd + S / R       Save / Restore tmux session
    Option + ?        Show this cheat sheet

  Terminal & Shell
    Ctrl + R          Fuzzy command history search (fzf)
    z <folder>        Jump to a frequent folder (zoxide)
    tmux-game         Interactive shortcut trainer

  Press any key to close...
EOF
stty raw -echo 2>/dev/null
dd bs=1 count=1 >/dev/null 2>&1
stty sane 2>/dev/null

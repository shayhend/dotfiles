# dotfiles

macOS terminal setup built around **Ghostty**, prefix-free **tmux**, parallel **Gemini CLI (`agy`)** panes, git-backed session restore, and an interactive tmux trainer.

![Ghostty + tmux + Gemini workspace](assets/demo.png)

## Stack

- **Ghostty** (`ghostty/config.ghostty`) — Warm linen light theme (`#f4efe6`) with GitHub Light Default ANSI colors, subtle 9% rainforest background texture, `Option` mapped to `Alt`, and `Cmd+S` / `Cmd+R` routed straight into tmux save/restore.
- **tmux** (`tmux/.tmux.conf`) — Top tab bar, green active pane borders, click-to-open `http(s)://` and `file://` links (`open-link.sh`), one-key Gemini session ID copy (`copy-agy-session.sh`), and a popup shortcut reference (`cheatsheet.sh`).
- **Crash-safe session restore** (`tmux/scripts/session-state.py`) — Debounced background auto-save to a local Git-versioned snapshot that restores windows, layouts, pane titles, working directories, and active `agy` conversations. Bare `tmux` auto-attaches or auto-restores after a reboot; `tmux-new` starts a fresh session.
- **tmux-game** (`bin/tmux-game`) — Interactive real-tmux shortcut trainer with a live 5-line progress HUD that walks through every tab, split, zoom, and Gemini binding hands-on.
- **contextual-mem** (`utilities/contextual-mem/`) — Zero-dependency local SQLite + FTS5 MCP memory server and lifecycle hooks (code only; runtime DB stays local and gitignored).
- **Shell & CLI** (`zsh/.zshrc`, `Brewfile`) — `fzf`, `zoxide`, `ripgrep`, `fd`, `jq`, `yq`, `gh`, `uv`, `pandoc`, `poppler`, `qpdf`, `typst`, `tesseract`, `imagemagick`, `ffmpeg`.

## Shortcuts (`Option = Alt` on macOS)

| Key | Action |
| --- | --- |
| `Option + T` | New tab (keeps current directory) |
| `Option + R` | Rename tab (blank restores auto-name) |
| `Option + P` / `N` | Previous / next tab |
| `Option + 1..9` | Jump directly to tab 1–9 |
| `Option + Q` | Smart split along the longer visual axis |
| `Option + O` | Magnify / un-magnify current pane |
| `Option + E` | Rename pane (blank restores auto-title) |
| `Option + G` | Launch Gemini (`agy`) in current shell pane |
| `Option + C` | Copy active Gemini conversation ID to clipboard |
| `Option + ?` | Open shortcut cheat-sheet popup |
| `Cmd + S` / `R` | Save / restore tmux session snapshot |
| `Ctrl + R` / `z` | Fuzzy command history (`fzf`) / directory jump (`zoxide`) |

## Layout

```text
.
├── ghostty/                 # Ghostty config + rainforest background texture
├── tmux/                    # .tmux.conf + link opener, cheatsheet, session-state.py
├── zsh/                     # .zshrc (auto-restore tmux wrapper, fzf, zoxide) + .zprofile
├── bin/tmux-game            # Interactive real-tmux shortcut trainer
├── utilities/contextual-mem # Local SQLite + FTS5 MCP server & hooks
├── Brewfile                 # Curated Homebrew CLI stack
├── install.sh               # Idempotent macOS symlink installer
└── AGENTS.md                # Strict no-private-info policy for contributors & agents
```

## Install

```sh
git clone https://github.com/shayhend/dotfiles.git ~/dotfiles
~/dotfiles/install.sh
brew bundle --file="$HOME/dotfiles/Brewfile"
```

Run `tmux-game` from a plain Ghostty tab to practice the shortcuts live.

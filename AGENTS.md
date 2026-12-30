# AGENTS.md

Rules for any AI agent or contributor modifying this repository.

## Non-Negotiable Privacy Policy

**Never commit or introduce private information anywhere in this repository** — including configs, scripts, docs, git commit metadata, or screenshots/GIFs.

Specifically, never include:
- **Secrets & credentials:** API keys, OAuth tokens, GitHub/Google/Slack tokens, cookies, `.env` files, Keychain dumps, or private SSH/GPG keys.
- **Personal identifiers:** Personal or institutional email addresses, phone numbers, real-name home directory paths (always use `$HOME` or `~` instead of `/Users/<name>`), or private hostnames.
- **Private runtime state:** SQLite memory databases (`*.db`, `*.db-wal`, `*.db-shm`), tmux session snapshots (`snapshot.json`), shell histories (`.zsh_history`), conversation transcripts, or personal notes.
- **Private context in visuals:** Any screenshot or GIF committed under `assets/` must be staged with synthetic/generic demo content (no personal emails, real course/lab/work files, private prompts, or personal usernames).
- **Git commit identity:** Keep local repo git config on a GitHub noreply email (`<id>+<username>@users.noreply.github.com`).

## Required Pre-Commit Check

Before committing or pushing any change:
1. Run a scan across staged files for hardcoded `/Users/` paths, email addresses, tokens, and database files:
   ```sh
   git diff --cached | grep -E '(/Users/|@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}|gh[pousr]_|AIza|sk-|BEGIN .* PRIVATE KEY)' || true
   ```
2. Confirm no runtime databases (`*.db`, `*.sqlite*`) or session snapshots (`snapshot.json`) are tracked.
3. Keep configs portable (macOS BSD `sed -E` / POSIX `sh`, `$HOME` instead of absolute user paths) and test shell/Python changes before committing.

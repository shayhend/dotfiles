#!/usr/bin/env python3
"""Crash-safe, git-versioned tmux session save & restore with native Gemini (agy) support.

State is stored atomically in ~/.local/share/tmux/state/snapshot.json (overridable via
TMUX_STATE_DIR) and deduplicated into a local Git repository in that directory.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
PRESENCE_RE = re.compile(r"/presence/([0-9a-f-]{36})\.lock$")
CONV_DB_RE = re.compile(r"/conversations/([0-9a-f-]{36})\.db$")
PLAIN_SHELLS = {"zsh", "-zsh", "bash", "-bash", "sh", "-sh", "fish", "-fish"}
AGY_FLAGS_WITH_VALUE = {
    "--add-dir",
    "--agent",
    "--conversation",
    "-r",
    "--resume",
    "--effort",
    "--hub-port",
    "--input-format",
    "--json-schema",
    "--log-file",
    "--mode",
    "--model",
    "--output-format",
    "--print-timeout",
    "--project",
    "--settings",
}
AGY_STRIP_VALUE_FLAGS = {"--conversation", "-r", "--resume"}
AGY_STRIP_BOOL_FLAGS = {"-c", "--continue"}


def state_dir() -> Path:
    return Path(
        os.environ.get("TMUX_STATE_DIR")
        or os.path.expanduser("~/.local/share/tmux/state")
    )


def agy_home() -> Path:
    return Path(
        os.environ.get("AGY_HOME")
        or os.path.expanduser("~/.gemini/antigravity-cli")
    )


def run_cmd(
    args: list[str], *, cwd: Path | None = None, check: bool = False
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=check,
    )


def tmux_cmd(args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return run_cmd(["tmux", *args], check=check)


def display_msg(msg: str, pane_id: str | None = None) -> None:
    cmd = ["display-message"]
    if pane_id:
        cmd.extend(["-t", pane_id])
    cmd.append(msg)
    tmux_cmd(cmd)


def ensure_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        run_cmd(["git", "init", "-q"], cwd=repo, check=True)
        run_cmd(["git", "config", "user.name", "tmux-autosave"], cwd=repo, check=True)
        run_cmd(["git", "config", "user.email", "tmux@localhost"], cwd=repo, check=True)
        run_cmd(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    gitignore = repo / ".gitignore"
    desired = ".save.lock\n.last_save_ts\n*.tmp.*\n"
    if not gitignore.exists() or gitignore.read_text() != desired:
        gitignore.write_text(desired)


def parse_agy_args(raw_args: str) -> tuple[list[str], str | None]:
    """Extract preserved agy flags and any fallback conversation ID from argv."""
    try:
        tokens = shlex.split(raw_args)
    except ValueError:
        tokens = raw_args.split()

    if not tokens:
        return [], None

    preserved: list[str] = []
    fallback_cid: str | None = None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in AGY_STRIP_BOOL_FLAGS:
            i += 1
            continue
        if tok in AGY_STRIP_VALUE_FLAGS:
            if i + 1 < len(tokens) and UUID_RE.match(tokens[i + 1]):
                fallback_cid = tokens[i + 1]
            i += 2
            continue
        matched_eq = False
        for flag in AGY_STRIP_VALUE_FLAGS:
            prefix = f"{flag}="
            if tok.startswith(prefix):
                val = tok[len(prefix) :]
                if UUID_RE.match(val):
                    fallback_cid = val
                matched_eq = True
                break
        if matched_eq:
            i += 1
            continue

        preserved.append(tok)
        if tok in AGY_FLAGS_WITH_VALUE and i + 1 < len(tokens):
            preserved.append(tokens[i + 1])
            i += 2
        else:
            i += 1

    return preserved, fallback_cid


def detect_agy_by_tty(ttys: list[str]) -> dict[str, dict[str, Any]]:
    """Map pane_tty -> {kind: 'agy', conversation_id, args} using one ps and one lsof."""
    tty_short_to_full: dict[str, str] = {}
    for tty in ttys:
        if tty.startswith("/dev/"):
            tty_short_to_full[tty[len("/dev/") :]] = tty
        elif tty:
            tty_short_to_full[tty] = tty

    if not tty_short_to_full:
        return {}

    # Query all processes on our pane TTYs in a single ps call.
    ps_res = run_cmd(
        ["ps", "-t", ",".join(tty_short_to_full.keys()), "-o", "pid=,tty=,args="]
    )
    if ps_res.returncode != 0:
        return {}

    pid_to_tty: dict[str, str] = {}
    pid_to_raw_args: dict[str, str] = {}
    tty_to_pids: dict[str, list[str]] = {}

    for line in ps_res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, tty_short, raw_args = parts
        if tty_short not in tty_short_to_full:
            continue
        try:
            first_tok = shlex.split(raw_args)[0]
        except (ValueError, IndexError):
            first_tok = raw_args.split(None, 1)[0]
        if os.path.basename(first_tok) == "agy":
            full_tty = tty_short_to_full[tty_short]
            pid_to_tty[pid] = full_tty
            pid_to_raw_args[pid] = raw_args
            tty_to_pids.setdefault(full_tty, []).append(pid)

    if not pid_to_tty:
        return {}

    # Single lsof call across all agy PIDs to find active presence/*.lock or conversations/*.db.
    home_prefix = str(agy_home().resolve())
    home_prefix_raw = str(agy_home())
    lsof_res = run_cmd(["lsof", "-n", "-P", "-p", ",".join(pid_to_tty.keys()), "-Fpn"])

    pid_locks: dict[str, list[tuple[float, str]]] = {}
    pid_dbs: dict[str, list[tuple[float, str]]] = {}
    cur_pid: str | None = None

    for line in lsof_res.stdout.splitlines():
        if not line:
            continue
        tag, val = line[0], line[1:]
        if tag == "p":
            cur_pid = val
        elif tag == "n" and cur_pid:
            if not (val.startswith(home_prefix) or val.startswith(home_prefix_raw)):
                continue
            m = PRESENCE_RE.search(val)
            if m and UUID_RE.match(m.group(1)):
                try:
                    mtime = os.path.getmtime(val)
                except OSError:
                    mtime = 0.0
                pid_locks.setdefault(cur_pid, []).append((mtime, m.group(1)))
                continue
            m = CONV_DB_RE.search(val)
            if m and UUID_RE.match(m.group(1)):
                try:
                    mtime = os.path.getmtime(val)
                except OSError:
                    mtime = 0.0
                pid_dbs.setdefault(cur_pid, []).append((mtime, m.group(1)))

    result: dict[str, dict[str, Any]] = {}
    for full_tty, pids in tty_to_pids.items():
        # Prefer newest PID if somehow multiple agy processes exist on one TTY.
        pid = sorted(pids, key=lambda p: int(p))[-1]
        preserved_args, fallback_cid = parse_agy_args(pid_to_raw_args[pid])
        cid: str | None = None
        if pid in pid_locks:
            cid = max(pid_locks[pid], key=lambda item: item[0])[1]
        elif pid in pid_dbs:
            cid = max(pid_dbs[pid], key=lambda item: item[0])[1]
        elif fallback_cid:
            cid = fallback_cid

        result[full_tty] = {
            "kind": "agy",
            "conversation_id": cid,
            "args": preserved_args,
        }
    return result


def capture_live_state() -> dict[str, Any] | None:
    sep = "\x1f"
    sess_res = tmux_cmd(
        [
            "list-sessions",
            "-F",
            sep.join(["#{session_name}", "#{session_attached}", "#{session_created}"]),
        ]
    )
    if sess_res.returncode != 0 or not sess_res.stdout.strip():
        return None

    active_session: str | None = None
    sessions_order: list[str] = []
    for line in sess_res.stdout.splitlines():
        if not line.strip():
            continue
        name, attached, _created = line.split(sep)
        if name.startswith("__tmux_restore_tmp_"):
            continue
        sessions_order.append(name)
        if attached != "0" and active_session is None:
            active_session = name
    if not sessions_order:
        return None
    if active_session is None:
        active_session = sessions_order[0]

    win_res = tmux_cmd(
        [
            "list-windows",
            "-a",
            "-F",
            sep.join(
                [
                    "#{session_name}",
                    "#{window_index}",
                    "#{window_name}",
                    "#{automatic-rename}",
                    "#{window_layout}",
                    "#{window_active}",
                    "#{window_zoomed_flag}",
                ]
            ),
        ]
    )
    if win_res.returncode != 0:
        return None

    pane_res = tmux_cmd(
        [
            "list-panes",
            "-a",
            "-F",
            sep.join(
                [
                    "#{session_name}",
                    "#{window_index}",
                    "#{pane_index}",
                    "#{pane_active}",
                    "#{pane_current_path}",
                    "#{pane_title}",
                    "#{allow-set-title}",
                    "#{pane_tty}",
                    "#{pane_current_command}",
                ]
            ),
        ]
    )
    if pane_res.returncode != 0:
        return None

    raw_panes: list[list[str]] = []
    ttys: list[str] = []
    for line in pane_res.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split(sep)
        if len(fields) != 9 or fields[0].startswith("__tmux_restore_tmp_"):
            continue
        raw_panes.append(fields)
        ttys.append(fields[7])

    agy_map = detect_agy_by_tty(ttys)
    local_host = socket.gethostname()

    panes_by_win: dict[tuple[str, int], list[dict[str, Any]]] = {}
    active_pane_by_win: dict[tuple[str, int], int] = {}

    for (
        sname,
        widx_s,
        pidx_s,
        pactive,
        cwd,
        ptitle,
        allow_set_title_s,
        ptty,
        _pcmd,
    ) in raw_panes:
        widx = int(widx_s)
        pidx = int(pidx_s)
        allow_set = allow_set_title_s != "0"
        if pactive == "1":
            active_pane_by_win[(sname, widx)] = pidx
        # Normalize default unmodified hostname title to "" so diffs stay clean.
        norm_title = "" if (allow_set and ptitle == local_host) else ptitle
        panes_by_win.setdefault((sname, widx), []).append(
            {
                "index": pidx,
                "cwd": cwd,
                "title": norm_title,
                "allow_set_title": allow_set,
                "app": agy_map.get(ptty),
            }
        )

    wins_by_sess: dict[str, list[dict[str, Any]]] = {}
    active_win_by_sess: dict[str, int] = {}

    for line in win_res.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split(sep)
        if len(fields) != 7 or fields[0].startswith("__tmux_restore_tmp_"):
            continue
        sname, widx_s, wname, auto_s, layout, wactive, zoomed_s = fields
        widx = int(widx_s)
        if wactive == "1":
            active_win_by_sess[sname] = widx
        panes = sorted(panes_by_win.get((sname, widx), []), key=lambda p: p["index"])
        wins_by_sess.setdefault(sname, []).append(
            {
                "index": widx,
                "name": wname,
                "automatic_rename": auto_s != "0",
                "layout": layout,
                "active_pane_index": active_pane_by_win.get(
                    (sname, widx), panes[0]["index"] if panes else 1
                ),
                "zoomed": zoomed_s == "1",
                "panes": panes,
            }
        )

    sessions_list: list[dict[str, Any]] = []
    for sname in sessions_order:
        wins = sorted(wins_by_sess.get(sname, []), key=lambda w: w["index"])
        if not wins:
            continue
        sessions_list.append(
            {
                "name": sname,
                "active_window_index": active_win_by_sess.get(sname, wins[0]["index"]),
                "windows": wins,
            }
        )

    if not sessions_list:
        return None

    return {
        "version": 1,
        "active_session": active_session,
        "sessions": sessions_list,
    }


def snapshot_stats(snap: dict[str, Any]) -> tuple[int, int, int, int]:
    sessions = snap.get("sessions", [])
    n_sess = len(sessions)
    n_wins = sum(len(s.get("windows", [])) for s in sessions)
    n_panes = 0
    n_agy = 0
    for s in sessions:
        for w in s.get("windows", []):
            for p in w.get("panes", []):
                n_panes += 1
                if (p.get("app") or {}).get("kind") == "agy":
                    n_agy += 1
    return n_sess, n_wins, n_panes, n_agy


def is_bare_bootstrap(snap: dict[str, Any]) -> bool:
    """True when the entire server is just 1 default empty shell session/window/pane."""
    sessions = snap.get("sessions", [])
    if len(sessions) != 1:
        return False
    wins = sessions[0].get("windows", [])
    if len(wins) != 1:
        return False
    w = wins[0]
    if not w.get("automatic_rename", True):
        return False
    panes = w.get("panes", [])
    if len(panes) != 1:
        return False
    p = panes[0]
    if p.get("app") is not None:
        return False
    if not p.get("allow_set_title", True) or p.get("title"):
        return False
    return True


def read_snapshot(repo: Path, rev: str | None = None) -> dict[str, Any] | None:
    if rev:
        res = run_cmd(["git", "show", f"{rev}:snapshot.json"], cwd=repo)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
        return None

    snap_file = repo / "snapshot.json"
    if snap_file.exists():
        try:
            return json.loads(snap_file.read_text())
        except (OSError, json.JSONDecodeError):
            pass

    # Crash fallback: recover last committed snapshot from local git HEAD.
    if (repo / ".git").exists():
        res = run_cmd(["git", "show", "HEAD:snapshot.json"], cwd=repo)
        if res.returncode == 0 and res.stdout.strip():
            try:
                return json.loads(res.stdout)
            except json.JSONDecodeError:
                pass
    return None


def atomic_write_text(path: Path, content: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        os.write(fd, content.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(path))


def update_last_ts(repo: Path) -> None:
    atomic_write_text(repo / ".last_save_ts", f"{int(time.time())}\n")


def is_non_default_tmux_socket() -> bool:
    """True when running inside a custom `tmux -L <name>` socket (not `default`)."""
    tmux_env = os.environ.get("TMUX", "")
    if not tmux_env:
        return False
    sock_path = tmux_env.split(",", 1)[0]
    return bool(sock_path) and os.path.basename(sock_path) != "default"


def cmd_save(args: argparse.Namespace) -> int:
    # Never let isolated `tmux -L <custom>` test servers clobber the user's real state.
    if args.auto and not os.environ.get("TMUX_STATE_DIR") and is_non_default_tmux_socket():
        return 0

    repo = state_dir()
    repo.mkdir(parents=True, exist_ok=True)

    # Fast-path debounce check before acquiring lock or spawning subprocesses.
    if args.debounce > 0:
        ts_file = repo / ".last_save_ts"
        try:
            last_ts = int(ts_file.read_text().strip())
            if time.time() - last_ts < args.debounce:
                return 0
        except (OSError, ValueError):
            pass

    lock_fd = os.open(str(repo / ".save.lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        lock_flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if args.auto else 0)
        try:
            fcntl.flock(lock_fd, lock_flags)
        except BlockingIOError:
            # Another save or restore is already in flight; skip silently.
            return 0

        snap = capture_live_state()
        if not snap:
            return 0

        # Crash-recovery guard: auto-save never overwrites a richer saved state with a bare
        # fresh post-reboot 1-pane shell before the user has pressed Cmd+R to restore.
        if args.auto and is_bare_bootstrap(snap):
            prev = read_snapshot(repo)
            if prev and not is_bare_bootstrap(prev):
                update_last_ts(repo)
                return 0

        ensure_git_repo(repo)
        payload = json.dumps(snap, indent=2, sort_keys=True) + "\n"
        snap_file = repo / "snapshot.json"

        changed = True
        if snap_file.exists():
            try:
                if snap_file.read_text() == payload:
                    changed = False
            except OSError:
                pass

        if changed:
            atomic_write_text(snap_file, payload)

        update_last_ts(repo)

        # Commit only when snapshot.json differs from git HEAD (or initial commit).
        n_sess, n_wins, n_panes, n_agy = snapshot_stats(snap)
        status_res = run_cmd(["git", "status", "--porcelain", "snapshot.json"], cwd=repo)
        has_head = run_cmd(["git", "rev-parse", "--verify", "HEAD"], cwd=repo).returncode == 0

        committed = False
        short_sha = ""
        if status_res.stdout.strip() or not has_head:
            run_cmd(["git", "add", "snapshot.json", ".gitignore"], cwd=repo, check=True)
            prefix = "auto" if args.auto else "manual"
            msg = (
                f"{prefix}: {n_sess}s {n_wins}w {n_panes}p ({n_agy} agy)"
            )
            c_res = run_cmd(["git", "commit", "-q", "-m", msg], cwd=repo)
            if c_res.returncode == 0:
                committed = True
        if has_head or committed:
            sha_res = run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd=repo)
            short_sha = sha_res.stdout.strip()

        if not args.auto and not args.quiet:
            agy_part = f", {n_agy} Gemini" if n_agy else ""
            rev_part = f" [{short_sha}]" if committed and short_sha else " [up to date]"
            display_msg(
                f"Saved: {n_sess}s, {n_wins}t, {n_panes}p{agy_part}{rev_part}",
                args.pane_id,
            )
        return 0
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def build_pane_command(pane: dict[str, Any], running_agy_ids: set[str]) -> list[str]:
    """Return optional command argv for tmux new-session/new-window/split-window."""
    app = pane.get("app")
    if not app or app.get("kind") != "agy":
        return []

    cid = app.get("conversation_id")
    if cid and cid in running_agy_ids:
        # Never launch a duplicate agy on an already-open conversation lock.
        return []

    agy_bin = os.environ.get("AGY_BIN") or "agy"
    agy_argv = [agy_bin, *app.get("args", [])]
    if cid:
        agy_argv.extend(["--conversation", cid])

    agy_cmd_str = " ".join(shlex.quote(tok) for tok in agy_argv)
    # Run inside login shell so PATH matches user's ~/.zprofile, then exec interactive zsh on exit.
    shell_script = f"{agy_cmd_str}; exec /bin/zsh -l"
    return ["/bin/zsh", "-lc", shell_script]


def safe_cwd(cwd: str) -> str:
    if cwd and os.path.isdir(cwd):
        return cwd
    return os.path.expanduser("~")


def apply_pane_metadata(pane_id: str, pane: dict[str, Any]) -> None:
    title = pane.get("title", "")
    allow_set = pane.get("allow_set_title", True)
    if not allow_set:
        tmux_cmd(["set-option", "-p", "-t", pane_id, "allow-set-title", "off"])
    if title:
        tmux_cmd(["select-pane", "-t", pane_id, "-T", title])
    elif not allow_set:
        tmux_cmd(["select-pane", "-t", pane_id, "-T", ""])


def populate_window(
    target_win: str,
    win: dict[str, Any],
    first_pane_id: str,
    running_agy_ids: set[str],
) -> int:
    """Split panes 2..N, apply layout, titles, rename, focus, and zoom. Returns agy count launched."""
    panes = sorted(win.get("panes", []), key=lambda p: p["index"])
    if not panes:
        return 0

    agy_launched = 0
    first_app = panes[0].get("app")
    if first_app and first_app.get("kind") == "agy":
        cid = first_app.get("conversation_id")
        if not cid or cid not in running_agy_ids:
            agy_launched += 1
            if cid:
                running_agy_ids.add(cid)

    pane_ids: dict[int, str] = {panes[0]["index"]: first_pane_id}
    apply_pane_metadata(first_pane_id, panes[0])

    for p in panes[1:]:
        cmd = build_pane_command(p, running_agy_ids)
        if cmd:
            agy_launched += 1
            cid = (p.get("app") or {}).get("conversation_id")
            if cid:
                running_agy_ids.add(cid)
        split_args = [
            "split-window",
            "-t",
            target_win,
            "-c",
            safe_cwd(p.get("cwd", "")),
            "-P",
            "-F",
            "#{pane_id}",
        ]
        split_args.extend(cmd)
        res = tmux_cmd(split_args)
        if res.returncode != 0:
            # Re-tile and retry once in case pane dimensions got tight.
            tmux_cmd(["select-layout", "-t", target_win, "tiled"])
            res = tmux_cmd(split_args)
        if res.returncode == 0:
            new_pid = res.stdout.strip()
            pane_ids[p["index"]] = new_pid
            apply_pane_metadata(new_pid, p)
            tmux_cmd(["select-layout", "-t", target_win, "tiled"])

    # Apply exact saved layout once all panes exist.
    layout = win.get("layout", "")
    if layout:
        tmux_cmd(["select-layout", "-t", target_win, layout])

    # Apply window title and automatic-rename lock.
    wname = win.get("name", "")
    auto_ren = win.get("automatic_rename", True)
    if not auto_ren and wname:
        tmux_cmd(["rename-window", "-t", target_win, "--", wname])
    else:
        tmux_cmd(["set-window-option", "-t", target_win, "automatic-rename", "on"])

    # Focus saved active pane and zoom if saved zoomed.
    active_pidx = win.get("active_pane_index", panes[0]["index"])
    active_pid = pane_ids.get(active_pidx, first_pane_id)
    tmux_cmd(["select-pane", "-t", active_pid])
    if win.get("zoomed", False) and len(pane_ids) > 1:
        tmux_cmd(["resize-pane", "-Z", "-t", active_pid])

    return agy_launched


def create_session_from_snapshot(
    sess: dict[str, Any],
    running_agy_ids: set[str],
    *,
    width: int | None = None,
    height: int | None = None,
) -> tuple[int, int, int]:
    """Create a complete tmux session. Returns (windows_created, panes_created, agy_launched)."""
    sname = sess["name"]
    wins = sorted(sess.get("windows", []), key=lambda w: w["index"])
    if not wins:
        return 0, 0, 0

    w_created = 0
    p_created = 0
    agy_launched = 0

    # Create session with first window.
    w0 = wins[0]
    p0 = sorted(w0.get("panes", []), key=lambda p: p["index"])[0]
    p0_cmd = build_pane_command(p0, running_agy_ids)
    ns_args = [
        "new-session",
        "-d",
        "-s",
        sname,
        "-c",
        safe_cwd(p0.get("cwd", "")),
    ]
    if width and width > 0 and height and height > 0:
        ns_args.extend(["-x", str(width), "-y", str(height)])
    ns_args.extend(
        [
            "-P",
            "-F",
            "#{window_id}\x1f#{pane_id}\x1f#{window_index}",
        ]
    )
    ns_args.extend(p0_cmd)
    res = tmux_cmd(ns_args)
    if res.returncode != 0:
        return 0, 0, 0

    win0_id, pane0_id, cur_w0_idx = res.stdout.strip().split("\x1f")
    if int(cur_w0_idx) != w0["index"]:
        tmux_cmd(["move-window", "-s", win0_id, "-t", f"{sname}:{w0['index']}"])

    agy_launched += populate_window(win0_id, w0, pane0_id, running_agy_ids)
    w_created += 1
    p_created += len(w0.get("panes", []))

    for w in wins[1:]:
        wp0 = sorted(w.get("panes", []), key=lambda p: p["index"])[0]
        wp0_cmd = build_pane_command(wp0, running_agy_ids)
        nw_args = [
            "new-window",
            "-d",
            "-t",
            f"{sname}:{w['index']}",
            "-c",
            safe_cwd(wp0.get("cwd", "")),
            "-P",
            "-F",
            "#{window_id}\x1f#{pane_id}",
        ]
        nw_args.extend(wp0_cmd)
        wres = tmux_cmd(nw_args)
        if wres.returncode != 0:
            # Fallback if target index occupied: create at end.
            nw_args[3] = f"{sname}:"
            wres = tmux_cmd(nw_args)
        if wres.returncode == 0:
            wid, pid = wres.stdout.strip().split("\x1f")
            agy_launched += populate_window(wid, w, pid, running_agy_ids)
            w_created += 1
            p_created += len(w.get("panes", []))

    active_widx = sess.get("active_window_index", wins[0]["index"])
    tmux_cmd(["select-window", "-t", f"{sname}:{active_widx}"])
    return w_created, p_created, agy_launched


def running_agy_conversation_ids(live: dict[str, Any] | None) -> set[str]:
    ids: set[str] = set()
    if not live:
        return ids
    for s in live.get("sessions", []):
        for w in s.get("windows", []):
            for p in w.get("panes", []):
                app = p.get("app")
                if app and app.get("kind") == "agy" and app.get("conversation_id"):
                    ids.add(app["conversation_id"])
    return ids


def cmd_restore(args: argparse.Namespace) -> int:
    repo = state_dir()
    repo.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(str(repo / ".save.lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        # Hold exclusive lock so tmux hooks triggered during restore never clobber snapshot.json.
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        snap = read_snapshot(repo, args.rev)
        if not snap or not snap.get("sessions"):
            if not args.quiet:
                display_msg("No saved tmux snapshot found", args.pane_id)
            return 1

        target_sess = snap.get("active_session") or snap["sessions"][0]["name"]
        live = capture_live_state()
        running_agy_ids = running_agy_conversation_ids(live)

        # Remember attached clients so we can switch them cleanly without detaching.
        clients_res = tmux_cmd(["list-clients", "-F", "#{client_tty}\x1f#{session_name}"])
        clients: list[tuple[str, str]] = []
        if clients_res.returncode == 0:
            for line in clients_res.stdout.splitlines():
                if "\x1f" in line:
                    ctty, csess = line.split("\x1f", 1)
                    clients.append((ctty, csess))

        # Case 1: Fresh/empty tmux (post-crash/reboot) -> clean full in-place restore.
        if live and is_bare_bootstrap(live):
            boot_name = live["sessions"][0]["name"]
            tmp_name = f"__tmux_restore_tmp_{os.getpid()}"
            tmux_cmd(["rename-session", "-t", boot_name, tmp_name])

            total_s, total_w, total_p, total_agy = 0, 0, 0, 0
            for sess in snap["sessions"]:
                w_c, p_c, a_c = create_session_from_snapshot(
                    sess, running_agy_ids, width=args.width, height=args.height
                )
                if w_c > 0:
                    total_s += 1
                    total_w += w_c
                    total_p += p_c
                    total_agy += a_c

            for ctty, _csess in clients:
                tmux_cmd(["switch-client", "-c", ctty, "-t", target_sess])

            tmux_cmd(["kill-session", "-t", tmp_name])
            update_last_ts(repo)

            if not args.quiet:
                agy_part = f", {total_agy} Gemini" if total_agy else ""
                display_msg(
                    f"Restored: {total_s}s, {total_w}t, {total_p}p{agy_part}"
                )
            if args.print_target:
                print(target_sess)
            return 0

        # Case 2: No server yet OR live non-empty tmux -> restore missing sessions/windows/agy safely.
        live_sessions = {s["name"]: s for s in (live or {}).get("sessions", [])}
        restored_s, restored_w, restored_p, restored_agy = 0, 0, 0, 0

        for sess in snap["sessions"]:
            sname = sess["name"]
            if sname not in live_sessions:
                w_c, p_c, a_c = create_session_from_snapshot(
                    sess, running_agy_ids, width=args.width, height=args.height
                )
                if w_c > 0:
                    restored_s += 1
                    restored_w += w_c
                    restored_p += p_c
                    restored_agy += a_c
                continue

            live_win_indices = {w["index"] for w in live_sessions[sname].get("windows", [])}
            for w in sorted(sess.get("windows", []), key=lambda item: item["index"]):
                if w["index"] not in live_win_indices:
                    wp0 = sorted(w.get("panes", []), key=lambda p: p["index"])[0]
                    wp0_cmd = build_pane_command(wp0, running_agy_ids)
                    nw_args = [
                        "new-window",
                        "-d",
                        "-t",
                        f"{sname}:{w['index']}",
                        "-c",
                        safe_cwd(wp0.get("cwd", "")),
                        "-P",
                        "-F",
                        "#{window_id}\x1f#{pane_id}",
                    ]
                    nw_args.extend(wp0_cmd)
                    wres = tmux_cmd(nw_args)
                    if wres.returncode == 0:
                        wid, pid = wres.stdout.strip().split("\x1f")
                        a_c = populate_window(wid, w, pid, running_agy_ids)
                        restored_w += 1
                        restored_p += len(w.get("panes", []))
                        restored_agy += a_c
                else:
                    # Window exists: recover any missing Gemini sessions from this window without disturbing live panes.
                    for p in sorted(w.get("panes", []), key=lambda item: item["index"]):
                        app = p.get("app")
                        if not app or app.get("kind") != "agy":
                            continue
                        cid = app.get("conversation_id")
                        if not cid or cid in running_agy_ids:
                            continue
                        cmd = build_pane_command(p, running_agy_ids)
                        if not cmd:
                            continue
                        split_args = [
                            "split-window",
                            "-d",
                            "-t",
                            f"{sname}:{w['index']}",
                            "-c",
                            safe_cwd(p.get("cwd", "")),
                            "-P",
                            "-F",
                            "#{pane_id}",
                            *cmd,
                        ]
                        sres = tmux_cmd(split_args)
                        if sres.returncode == 0:
                            new_pid = sres.stdout.strip()
                            apply_pane_metadata(new_pid, p)
                            running_agy_ids.add(cid)
                            restored_p += 1
                            restored_agy += 1

        update_last_ts(repo)

        if not args.quiet:
            if restored_s or restored_w or restored_p:
                parts = []
                if restored_s:
                    parts.append(f"{restored_s}s")
                if restored_w:
                    parts.append(f"{restored_w}t")
                if restored_p:
                    parts.append(f"{restored_p}p")
                if restored_agy:
                    parts.append(f"{restored_agy} Gemini")
                display_msg(f"Restored missing: {', '.join(parts)}", args.pane_id)
            else:
                _, n_wins, _, n_agy = snapshot_stats(snap)
                agy_part = f", {n_agy} Gemini" if n_agy else ""
                display_msg(
                    f"Already running ({n_wins} tabs{agy_part} active)", args.pane_id
                )
        if args.print_target:
            print(target_sess)
        return 0
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def cmd_status(args: argparse.Namespace) -> int:
    repo = state_dir()
    snap = read_snapshot(repo, args.rev)
    if not snap:
        print(f"No saved snapshot in {repo}")
        return 1
    n_s, n_w, n_p, n_agy = snapshot_stats(snap)
    print(f"State dir: {repo}")
    print(f"Snapshot:  {n_s} session(s), {n_w} window(s), {n_p} pane(s), {n_agy} Gemini session(s)")
    for s in snap["sessions"]:
        print(f"  Session {s['name']!r} (active window {s['active_window_index']}):")
        for w in s["windows"]:
            lock_str = "locked" if not w["automatic_rename"] else "auto"
            print(f"    Tab {w['index']}: {w['name']!r} ({lock_str}, {len(w['panes'])} panes)")
            for p in w["panes"]:
                app = p.get("app")
                app_s = (
                    f"agy:{app.get('conversation_id') or 'new'} {' '.join(app.get('args', []))}".strip()
                    if app
                    else "shell"
                )
                print(
                    f"      Pane {p['index']}: title={p['title']!r} allow={p['allow_set_title']} cwd={p['cwd']} [{app_s}]"
                )
    if (repo / ".git").exists():
        log_res = run_cmd(["git", "log", "-n", "5", "--oneline", "--date=short", "--format=%h %ad %s"], cwd=repo)
        if log_res.stdout.strip():
            print("Recent git commits:")
            for line in log_res.stdout.splitlines():
                print(f"  {line}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Save & restore tmux sessions with Gemini (agy) support.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_save = sub.add_parser("save", help="Save current tmux state atomically + git commit")
    p_save.add_argument("--auto", action="store_true", help="Background auto-save mode (silent + bootstrap-safe)")
    p_save.add_argument("--debounce", type=int, default=0, help="Skip if saved within N seconds")
    p_save.add_argument("--quiet", action="store_true", help="Suppress tmux status-bar message")
    p_save.add_argument("--pane-id", default=None, help="Target pane ID for status-bar message")
    p_save.set_defaults(func=cmd_save)

    p_restore = sub.add_parser("restore", help="Restore tmux state from latest snapshot or git rev")
    p_restore.add_argument("--rev", default=None, help="Optional git revision (e.g. HEAD~1)")
    p_restore.add_argument("--pane-id", default=None, help="Target pane ID for status-bar message")
    p_restore.add_argument("--quiet", action="store_true", help="Suppress tmux status-bar message")
    p_restore.add_argument("--print-target", action="store_true", help="Print restored active session name to stdout")
    p_restore.add_argument("--width", type=int, default=None, help="Initial window width when starting server")
    p_restore.add_argument("--height", type=int, default=None, help="Initial window height when starting server")
    p_restore.set_defaults(func=cmd_restore)

    p_status = sub.add_parser("status", help="Inspect latest saved snapshot and git history")
    p_status.add_argument("--rev", default=None, help="Optional git revision")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

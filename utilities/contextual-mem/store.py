#!/usr/bin/env python3
"""Local SQLite + FTS5 high-integrity contextual memory store.

Derived from tickernelz/opencode-mem + gdpval-diagnostic-eval/CLAUDE.md discipline:
- Dual-scope (global + project) SQLite store with WAL concurrency
- Evidence-backed profile entries with explicit precedence:
    policy (non-negotiable) > feedback_calibration / preference > mistake_lesson > workflow > project_fact
- Session-context calibration via Antigravity's transcript.jsonl (word/char/line/tool metrics)
- Credential & <private> tag redaction at the write boundary
- Evidence-preserving amendments (`amendment_reason` + superseded_by audit chain)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(
    os.environ.get("CONTEXTUAL_MEM_DB", os.path.expanduser("~/.local/share/contextual-mem/memory.db"))
)

VALID_KINDS = ("policy", "feedback_calibration", "preference", "mistake_lesson", "workflow", "project_fact")
VALID_STATUSES = ("active", "superseded", "archived")

_REDACT_PATTERNS = [
    (re.compile(r"<private>.*?</private>", re.S | re.I), "[REDACTED_PRIVATE]"),
    (re.compile(r"<private>.*$", re.S | re.I), "[REDACTED_PRIVATE]"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----.*?-----END [A-Z0-9 ]+ PRIVATE KEY-----", re.S), "[REDACTED_PEM_KEY]"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----.*$", re.S), "[REDACTED_PEM_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bGOCSPX-[0-9A-Za-z_-]{16,}\b"), "[REDACTED_GOOGLE_SECRET]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd)\s*[:=]\s*['\"]?([^\s'\",;]{8,})['\"]?"), r"\1=[REDACTED]"),
]


def redact(text: str | None) -> str:
    if not text:
        return ""
    out = str(text)
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path or DEFAULT_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    _init_schema(conn)
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL DEFAULT 'global',
            kind TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            rule_text TEXT NOT NULL,
            applicability TEXT NOT NULL,
            non_goals TEXT NOT NULL DEFAULT '',
            root_cause TEXT NOT NULL DEFAULT '',
            verification_check TEXT NOT NULL DEFAULT '',
            amendment_reason TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 0.8,
            status TEXT NOT NULL DEFAULT 'active',
            superseded_by INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            conversation_id TEXT NOT NULL DEFAULT '',
            step_index INTEGER,
            raw_feedback TEXT NOT NULL DEFAULT '',
            preceding_user_prompt TEXT NOT NULL DEFAULT '',
            preceding_assistant_chars INTEGER,
            preceding_assistant_words INTEGER,
            preceding_assistant_lines INTEGER,
            preceding_assistant_excerpt TEXT NOT NULL DEFAULT '',
            preceding_tool_calls INTEGER,
            task_type TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_memories_status_scope ON memories(status, scope);
        CREATE INDEX IF NOT EXISTS idx_evidence_memory_id ON evidence(memory_id);

        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            title,
            rule_text,
            applicability,
            non_goals,
            category,
            content='memories',
            content_rowid='id',
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, title, rule_text, applicability, non_goals, category)
            VALUES (new.id, new.title, new.rule_text, new.applicability, new.non_goals, new.category);
        END;

        CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, title, rule_text, applicability, non_goals, category)
            VALUES ('delete', old.id, old.title, old.rule_text, old.applicability, old.non_goals, old.category);
        END;

        CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, title, rule_text, applicability, non_goals, category)
            VALUES ('delete', old.id, old.title, old.rule_text, old.applicability, old.non_goals, old.category);
            INSERT INTO memories_fts(rowid, title, rule_text, applicability, non_goals, category)
            VALUES (new.id, new.title, new.rule_text, new.applicability, new.non_goals, new.category);
        END;
        """
    )
    # Idempotent migrations for existing v1 databases
    _ensure_column(conn, "memories", "root_cause", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "memories", "verification_check", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "memories", "amendment_reason", "TEXT NOT NULL DEFAULT ''")


def find_transcript_path(conversation_id: str) -> Path | None:
    if not conversation_id or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", conversation_id):
        return None
    for app_dir in ("antigravity-cli", "antigravity", "antigravity-ide"):
        candidate = (
            Path.home()
            / ".gemini"
            / app_dir
            / "brain"
            / conversation_id
            / ".system_generated"
            / "logs"
            / "transcript.jsonl"
        )
        if candidate.is_file():
            return candidate
    return None


def _clean_user_request(raw: str) -> str:
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.S)
    return (m.group(1) if m else raw).strip()


def _text_metrics(text: str) -> dict[str, int]:
    stripped = text.strip()
    if not stripped:
        return {"chars": 0, "words": 0, "lines": 0, "paragraphs": 0}
    lines = stripped.splitlines()
    paragraphs = [p for p in re.split(r"\n\s*\n", stripped) if p.strip()]
    return {
        "chars": len(stripped),
        "words": len(stripped.split()),
        "lines": len(lines),
        "paragraphs": len(paragraphs),
    }


def inspect_transcript_context(
    transcript_path: str | Path | None = None,
    conversation_id: str = "",
    turns: int = 3,
    excerpt_chars: int = 360,
) -> dict[str, Any]:
    """Extract quantitative and qualitative session context from the last N turns."""
    path: Path | None = Path(transcript_path) if transcript_path else None
    if (path is None or not path.is_file()) and conversation_id:
        path = find_transcript_path(conversation_id)
    if path is None or not path.is_file():
        return {"found": False, "turns": []}

    full_path = path.with_name("transcript_full.jsonl")
    full_by_step: dict[int, dict[str, Any]] = {}

    entries: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return {"found": False, "turns": []}

    turn_list: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for entry in entries:
        etype = entry.get("type")
        step_idx = entry.get("step_index")
        if etype == "USER_INPUT":
            if cur is not None:
                turn_list.append(cur)
            cur = {
                "user_step_index": step_idx,
                "user_prompt": redact(_clean_user_request(str(entry.get("content", "")))),
                "assistant_responses": [],
                "tool_calls": [],
                "failed_steps": 0,
                "last_assistant_step_index": None,
                "model": "",
            }
        elif etype == "GENERIC" and cur is not None:
            ec = entry.get("exit_code")
            if isinstance(ec, int) and ec != 0:
                cur["failed_steps"] += 1
        elif etype == "PLANNER_RESPONSE" and cur is not None:
            if entry.get("model"):
                cur["model"] = str(entry.get("model"))
            for tc in entry.get("tool_calls") or []:
                cur["tool_calls"].append(
                    str(tc.get("name") or tc.get("function") or "tool") if isinstance(tc, dict) else str(tc)
                )
            content = entry.get("content")
            if isinstance(content, str) and content.strip():
                if "content" in (entry.get("truncated_fields") or []) and full_path.is_file() and step_idx is not None:
                    if not full_by_step:
                        try:
                            with full_path.open("r", encoding="utf-8", errors="replace") as ff:
                                for fl in ff:
                                    try:
                                        fd = json.loads(fl)
                                        if "step_index" in fd:
                                            full_by_step[int(fd["step_index"])] = fd
                                    except Exception:
                                        continue
                        except OSError:
                            pass
                    full_entry = full_by_step.get(int(step_idx))
                    if full_entry and isinstance(full_entry.get("content"), str):
                        content = full_entry["content"]
                cur["assistant_responses"].append(content)
                cur["last_assistant_step_index"] = step_idx

    if cur is not None:
        turn_list.append(cur)

    selected = turn_list[-max(1, min(turns, 8)):]
    summaries: list[dict[str, Any]] = []
    for t in selected:
        joined = "\n\n".join(t["assistant_responses"]).strip()
        metrics = _text_metrics(joined)
        redacted_resp = redact(joined)
        excerpt = redacted_resp[:excerpt_chars] + ("..." if len(redacted_resp) > excerpt_chars else "")
        summaries.append(
            {
                "user_step_index": t["user_step_index"],
                "assistant_step_index": t["last_assistant_step_index"],
                "user_prompt": t["user_prompt"][:500],
                "model": t["model"],
                "tool_call_count": len(t["tool_calls"]),
                "failed_tool_steps": t["failed_steps"],
                "tool_names": t["tool_calls"][:12],
                "assistant_chars": metrics["chars"],
                "assistant_words": metrics["words"],
                "assistant_lines": metrics["lines"],
                "assistant_paragraphs": metrics["paragraphs"],
                "assistant_excerpt": excerpt,
            }
        )

    return {
        "found": True,
        "transcript_path": str(path),
        "total_turns": len(turn_list),
        "turns": summaries,
    }


def record_memory(
    *,
    kind: str,
    category: str,
    title: str,
    rule_text: str,
    applicability: str,
    non_goals: str = "",
    root_cause: str = "",
    verification_check: str = "",
    amendment_reason: str = "",
    scope: str = "global",
    confidence: float = 0.85,
    raw_feedback: str = "",
    conversation_id: str = "",
    transcript_path: str = "",
    task_type: str = "",
    supersedes_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    if kind not in VALID_KINDS:
        raise ValueError(f"kind must be one of {VALID_KINDS}, got {kind!r}")
    if not (0.0 <= float(confidence) <= 1.0):
        raise ValueError("confidence must be between 0.0 and 1.0")
    if not title.strip() or not rule_text.strip() or not applicability.strip():
        raise ValueError("title, rule_text, and applicability must all be non-empty")

    r_scope = redact(scope.strip() or "global")
    r_cat = redact(category.strip())
    r_title = redact(title.strip())
    r_rule = redact(rule_text.strip())
    r_app = redact(applicability.strip())
    r_non = redact(non_goals.strip())
    r_rc = redact(root_cause.strip())
    r_vc = redact(verification_check.strip())
    r_ar = redact(amendment_reason.strip())
    r_fb = redact(raw_feedback.strip())
    now = utc_now()

    ctx = inspect_transcript_context(transcript_path=transcript_path or None, conversation_id=conversation_id, turns=2)
    anchor: dict[str, Any] = {}
    if ctx.get("found") and ctx.get("turns"):
        turns_arr = ctx["turns"]
        if len(turns_arr) >= 2 and turns_arr[-1]["assistant_words"] == 0:
            anchor = turns_arr[-2]
        else:
            anchor = turns_arr[-1]

    with connect(db_path) as conn:
        existing = conn.execute(
            """
            SELECT id, confidence FROM memories
            WHERE status = 'active' AND scope = ? AND category = ? AND lower(title) = lower(?)
            LIMIT 1
            """,
            (r_scope, r_cat, r_title),
        ).fetchone()

        if existing and supersedes_id is None:
            mem_id = int(existing["id"])
            new_conf = min(1.0, max(float(existing["confidence"]), float(confidence)) + 0.05)
            conn.execute(
                """
                UPDATE memories
                SET rule_text = ?, applicability = ?, non_goals = ?,
                    root_cause = CASE WHEN ? != '' THEN ? ELSE root_cause END,
                    verification_check = CASE WHEN ? != '' THEN ? ELSE verification_check END,
                    confidence = ?, updated_at = ?
                WHERE id = ?
                """,
                (r_rule, r_app, r_non, r_rc, r_rc, r_vc, r_vc, new_conf, now, mem_id),
            )
            action = "reinforced"
        else:
            cur = conn.execute(
                """
                INSERT INTO memories (
                    scope, kind, category, title, rule_text, applicability, non_goals,
                    root_cause, verification_check, amendment_reason,
                    confidence, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    r_scope, kind, r_cat, r_title, r_rule, r_app, r_non,
                    r_rc, r_vc, r_ar, float(confidence), now, now,
                ),
            )
            mem_id = int(cur.lastrowid)
            action = "created"

            if supersedes_id is not None:
                conn.execute(
                    """
                    UPDATE memories
                    SET status = 'superseded', superseded_by = ?, updated_at = ?
                    WHERE id = ? AND status = 'active'
                    """,
                    (mem_id, now, int(supersedes_id)),
                )
                action = "superseded"

        conn.execute(
            """
            INSERT INTO evidence (
                memory_id, conversation_id, step_index, raw_feedback,
                preceding_user_prompt, preceding_assistant_chars,
                preceding_assistant_words, preceding_assistant_lines,
                preceding_assistant_excerpt, preceding_tool_calls,
                task_type, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mem_id,
                redact(conversation_id),
                anchor.get("assistant_step_index"),
                r_fb,
                redact(anchor.get("user_prompt", "")),
                anchor.get("assistant_chars"),
                anchor.get("assistant_words"),
                anchor.get("assistant_lines"),
                redact(anchor.get("assistant_excerpt", "")),
                anchor.get("tool_call_count"),
                redact(task_type),
                now,
            ),
        )
        conn.commit()

    return {
        "action": action,
        "memory_id": mem_id,
        "scope": r_scope,
        "kind": kind,
        "category": r_cat,
        "title": r_title,
        "anchored_metrics": {
            "words": anchor.get("assistant_words"),
            "lines": anchor.get("assistant_lines"),
            "chars": anchor.get("assistant_chars"),
            "tool_calls": anchor.get("tool_call_count"),
        }
        if anchor
        else None,
    }


def supersede_memory(
    old_id: int,
    *,
    title: str | None = None,
    rule_text: str,
    applicability: str,
    amendment_reason: str,
    non_goals: str = "",
    raw_feedback: str = "",
    conversation_id: str = "",
    confidence: float = 0.9,
    db_path: Path | None = None,
) -> dict[str, Any]:
    if not amendment_reason or not amendment_reason.strip():
        raise ValueError("amendment_reason is required to preserve audit trail of why the old rule changed")
    with connect(db_path) as conn:
        old = conn.execute("SELECT * FROM memories WHERE id = ?", (int(old_id),)).fetchone()
        if not old:
            raise ValueError(f"Memory id {old_id} not found")
        scope = old["scope"]
        kind = old["kind"]
        category = old["category"]
        new_title = title or old["title"]
        old_rule = old["rule_text"]
    full_reason = f"Replaced #{old_id} ({old_rule[:120]}): {amendment_reason.strip()}"
    return record_memory(
        kind=kind,
        category=category,
        title=new_title,
        rule_text=rule_text,
        applicability=applicability,
        non_goals=non_goals,
        amendment_reason=full_reason,
        scope=scope,
        confidence=confidence,
        raw_feedback=raw_feedback,
        conversation_id=conversation_id,
        supersedes_id=old_id,
        db_path=db_path,
    )


def forget_memory(memory_id: int, db_path: Path | None = None) -> dict[str, Any]:
    now = utc_now()
    with connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE memories SET status = 'archived', updated_at = ? WHERE id = ? AND status != 'archived'",
            (now, int(memory_id)),
        )
        conn.commit()
        return {"archived": cur.rowcount > 0, "memory_id": int(memory_id)}


def _sanitize_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]{2,}", query)
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:12])


def search_memories(
    query: str,
    *,
    scope: str = "all",
    limit: int = 8,
    include_evidence: bool = True,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    fts_q = _sanitize_fts_query(query)
    if not fts_q:
        return []
    limit = max(1, min(int(limit), 25))

    with connect(db_path) as conn:
        params: list[Any] = [fts_q]
        scope_sql = ""
        if scope and scope != "all":
            scope_sql = " AND (m.scope = 'global' OR m.scope = ?)"
            params.append(scope)
        params.append(limit)

        rows = conn.execute(
            f"""
            SELECT m.*, bm25(memories_fts) AS rank
            FROM memories_fts
            JOIN memories m ON m.id = memories_fts.rowid
            WHERE memories_fts MATCH ? AND m.status = 'active'{scope_sql}
            ORDER BY rank ASC, m.confidence DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

        results = []
        for r in rows:
            item = dict(r)
            item.pop("rank", None)
            if include_evidence:
                ev = conn.execute(
                    """
                    SELECT conversation_id, step_index, raw_feedback,
                           preceding_assistant_words, preceding_assistant_lines,
                           preceding_assistant_chars, task_type, created_at
                    FROM evidence WHERE memory_id = ?
                    ORDER BY id DESC LIMIT 3
                    """,
                    (r["id"],),
                ).fetchall()
                item["evidence"] = [dict(e) for e in ev]
            results.append(item)
        return results


def get_profile(workspace: str = "", db_path: Path | None = None) -> dict[str, Any]:
    project_scope = f"project:{os.path.abspath(workspace)}" if workspace else ""
    order_sql = """
        ORDER BY
            CASE kind
                WHEN 'policy' THEN 1
                WHEN 'feedback_calibration' THEN 2
                WHEN 'preference' THEN 3
                WHEN 'mistake_lesson' THEN 4
                WHEN 'workflow' THEN 5
                ELSE 6
            END,
            confidence DESC, updated_at DESC
    """
    with connect(db_path) as conn:
        if project_scope:
            rows = conn.execute(
                f"SELECT * FROM memories WHERE status = 'active' AND (scope = 'global' OR scope = ?) {order_sql} LIMIT 30",
                (project_scope,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM memories WHERE status = 'active' AND scope = 'global' {order_sql} LIMIT 25"
            ).fetchall()

        items = []
        for r in rows:
            d = dict(r)
            ev = conn.execute(
                """
                SELECT raw_feedback, preceding_assistant_words, preceding_assistant_lines, created_at
                FROM evidence WHERE memory_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (r["id"],),
            ).fetchone()
            if ev:
                d["latest_evidence"] = dict(ev)
            items.append(d)

    return {"workspace": workspace, "active_count": len(items), "memories": items}


def format_profile_markdown(profile: dict[str, Any]) -> str:
    mems = profile.get("memories") or []
    if not mems:
        return ""
    lines = [
        "<contextual_memory_profile>",
        "Precedence: NON-NEGOTIABLES (policy) > CALIBRATED PREFERENCES > MISTAKE LESSONS > PROJECT FACTS.",
        "Efficiency or brevity preferences NEVER override non-negotiable policies.",
        "Auto-memory duty: Automatically and silently capture user corrections, preferences, and root-cause mistake lessons via `memory_record_feedback` / `memory_supersede` without waiting to be asked.",
    ]
    for m in mems:
        anchor_str = ""
        ev = m.get("latest_evidence") or {}
        if ev.get("preceding_assistant_words"):
            anchor_str = f" [calibrated vs {ev['preceding_assistant_words']}w/{ev.get('preceding_assistant_lines', '?')}L]"
        extras = []
        if m.get("root_cause"):
            extras.append(f"Root cause: {m['root_cause']}")
        if m.get("verification_check"):
            extras.append(f"Check: {m['verification_check']}")
        if m.get("non_goals"):
            extras.append(f"Do NOT apply when: {m['non_goals']}")
        extra_str = (" | " + " | ".join(extras)) if extras else ""
        lines.append(
            f"- [#{m['id']} {m['kind']}/{m['category']} conf={m['confidence']:.2f}]{anchor_str} "
            f"{m['title']}: {m['rule_text']} (Applies: {m['applicability']}{extra_str})"
        )
    lines.append("</contextual_memory_profile>")
    return "\n".join(lines)

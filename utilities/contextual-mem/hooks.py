#!/usr/bin/env python3
"""Antigravity lifecycle hooks for contextual-mem & outbound email safety.

Events:
  session_start  - Injects active precedence-ordered profile once per conversation.
  pre_invocation - Runs only on invocationNum == 0:
                   1) Contextual FTS5 recall for relevant project/mistake/workflow memories
                   2) Detects natural user feedback/corrections AND preceding failed tool
                      recoveries, injecting exact preceding-turn metrics from transcript.jsonl
                      so the agent automatically records calibrated memories with zero friction.
  email_guard    - PreToolUse mechanical seatbelt: forces explicit user approval
                   (`force_ask`) before any outbound email send command or MCP tool.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import store

FEEDBACK_PATTERNS = re.compile(
    r"(?i)\b("
    r"too verbose|too long|too wordy|too brief|too short|be more concise|more concise|shorter|"
    r"less verbose|more detail|less detail|keep it brief|keep it short|too much|"
    r"don't do|do not do|don't make me|stop doing|stop saying|stop asking|skip the|no need to|"
    r"from now on|going forward|in the future|next time|remember that|from here on|by default|"
    r"always ask|always use|always do|never do|never use|prefer|instead of|rather than|"
    r"i like it when|i don't like|i hate|not a happy camper|make sure to|should be|shouldn't|should not|"
    r"why did you|looks like nonsense|hard to read|too messy|too noisy|no bloat|less bloat|"
    r"that's wrong|that was wrong|you missed|don't assume|annoying|clunky|frictionless"
    r")\b"
)

EMAIL_SEND_CMD = re.compile(
    r"(?i)(?:^|[;&|(\s])(?:/[^\s]*/)?("
    r"gmail\s+(?:send|reply|forward|drafts?\s+send)|"
    r"gog\s+gmail\s+send|"
    r"gws\s+gmail\s+.*send|"
    r"himalaya\s+(?:message\s+)?send|"
    r"sendmail\b|"
    r"mailx?\s+-s\b|"
    r"osascript\b.*\bMail\b.*\bsend\b"
    r")"
)

EMAIL_SEND_TOOL = re.compile(r"(?i)(gmail|mail|email).*(send|reply|forward)")


def _read_payload() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    return json.loads(raw)


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _load_state(artifact_dir: str) -> tuple[Path | None, dict[str, Any]]:
    if not artifact_dir:
        return None, {}
    p = Path(artifact_dir) / "scratch" / ".contextual_mem_state.json"
    if not p.is_file():
        return p, {}
    try:
        return p, json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return p, {}


def _save_state(path: Path | None, data: dict[str, Any]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    workspaces = payload.get("workspacePaths") or []
    workspace = workspaces[0] if workspaces else (payload.get("cwd") or "")
    profile = store.get_profile(workspace=workspace)
    md = store.format_profile_markdown(profile)
    if not md:
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": md}}]}


def handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}

    user_input = (payload.get("lastUserInput") or "").strip()
    if not user_input:
        return {}

    conv_id = payload.get("conversationId") or ""
    artifact_dir = payload.get("artifactDirectoryPath") or ""
    transcript_path = payload.get("transcriptPath") or ""
    workspaces = payload.get("workspacePaths") or []
    workspace = workspaces[0] if workspaces else (payload.get("cwd") or "")
    project_scope = f"project:{os.path.abspath(workspace)}" if workspace else "all"

    state_path, state = _load_state(artifact_dir)
    seen_ids: set[int] = set(state.get("injected_memory_ids") or [])
    last_feedback_step = state.get("last_feedback_step")

    notes: list[str] = []

    # 1. Contextual recall for relevant project/mistake/workflow memories not yet injected
    hits = store.search_memories(user_input, scope=project_scope, limit=4, include_evidence=False)
    fresh_hits = [h for h in hits if int(h["id"]) not in seen_ids and h.get("scope") != "global"]
    if fresh_hits:
        lines = ["<contextual_memory_recall>"]
        for h in fresh_hits:
            seen_ids.add(int(h["id"]))
            lines.append(
                f"- [#{h['id']} {h['kind']}/{h['category']}] {h['title']}: {h['rule_text']} "
                f"(Applies: {h['applicability']})"
            )
        lines.append("</contextual_memory_recall>")
        notes.append("\n".join(lines))

    # 2. Automatic zero-friction feedback calibration cue
    if FEEDBACK_PATTERNS.search(user_input):
        ctx = store.inspect_transcript_context(
            transcript_path=transcript_path or None,
            conversation_id=conv_id,
            turns=2,
        )
        anchor = None
        if ctx.get("found") and ctx.get("turns"):
            turns_arr = ctx["turns"]
            if len(turns_arr) >= 2 and turns_arr[-1]["assistant_words"] == 0:
                anchor = turns_arr[-2]
            elif turns_arr[-1]["assistant_words"] > 0:
                anchor = turns_arr[-1]

        step_key = anchor.get("assistant_step_index") if anchor else user_input[:40]
        if step_key != last_feedback_step:
            state["last_feedback_step"] = step_key
            if anchor:
                cue = (
                    "<feedback_calibration_cue>\n"
                    f"Potential user feedback/preference detected. Preceding assistant response was "
                    f"{anchor['assistant_words']} words / {anchor['assistant_lines']} lines / "
                    f"{anchor['assistant_chars']} chars ({anchor['tool_call_count']} tool calls, "
                    f"{anchor.get('failed_tool_steps', 0)} failed steps) "
                    f"in reply to: {anchor['user_prompt'][:160]!r}.\n"
                    "If this message contains a durable preference, correction, or policy, record it AUTOMATICALLY "
                    "and silently (never wait for the user to say 'commit this to memory'):\n"
                    "- Call `memory_record_feedback` (or `memory_supersede` with `amendment_reason` if refining an existing rule) "
                    "anchored to this session context (`applicability`, `non_goals`, `conversation_id`).\n"
                    "- Update ~/.gemini/GEMINI.md only for durable top-level global policies.\n"
                    "</feedback_calibration_cue>"
                )
            else:
                cue = (
                    "<feedback_calibration_cue>\n"
                    "Potential user feedback/preference detected. If durable, automatically record a calibrated rule "
                    "with `applicability` and `non_goals` via `memory_record_feedback` (never wait to be asked).\n"
                    "</feedback_calibration_cue>"
                )
            notes.append(cue)

    state["injected_memory_ids"] = sorted(seen_ids)
    _save_state(state_path, state)

    if not notes:
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(notes)}}]}


def handle_email_guard(payload: dict[str, Any]) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    name = str(tc.get("name") or "")
    args = tc.get("args") or {}

    if name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("commandLine") or "")
        if EMAIL_SEND_CMD.search(cmd):
            return {
                "decision": "force_ask",
                "reason": "Outbound email send detected — requires your explicit authorization.",
            }
    elif EMAIL_SEND_TOOL.search(name):
        return {
            "decision": "force_ask",
            "reason": f"Outbound email tool ({name}) requires your explicit authorization.",
        }

    return {"decision": "allow"}


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    payload = _read_payload()
    if event == "session_start":
        _emit(handle_session_start(payload))
    elif event == "pre_invocation":
        _emit(handle_pre_invocation(payload))
    elif event == "email_guard":
        _emit(handle_email_guard(payload))
    else:
        _emit({})


if __name__ == "__main__":
    main()

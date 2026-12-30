#!/usr/bin/env python3
"""Zero-dependency stdio MCP server for contextual-mem."""

from __future__ import annotations

import json
import sys
from typing import Any

import store

SERVER_INFO = {"name": "contextual-mem", "version": "1.1.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "memory_inspect_recent_context",
        "description": (
            "Inspect the last N turns of a conversation's transcript.jsonl with exact quantitative "
            "metrics (word/char/line/paragraph counts, tool calls, failed steps, user prompts, and redacted excerpts). "
            "Call this before recording concise user feedback so the stored preference is calibrated against the actual response."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Active conversation UUID."},
                "transcript_path": {"type": "string", "description": "Optional explicit path to transcript.jsonl."},
                "turns": {"type": "integer", "default": 3, "minimum": 1, "maximum": 8},
            },
        },
    },
    {
        "name": "memory_record_feedback",
        "description": (
            "Record a high-integrity, context-calibrated memory automatically (never wait for the user to ask "
            "'commit this to memory'). Supports: policy (non-negotiable), feedback_calibration, preference, "
            "mistake_lesson (engineering root cause + preventive rule), workflow, and project_fact. "
            "Automatically redacts secrets and attaches quantitative session evidence from transcript.jsonl."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["kind", "category", "title", "rule_text", "applicability"],
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["policy", "feedback_calibration", "preference", "mistake_lesson", "workflow", "project_fact"],
                },
                "category": {"type": "string", "description": "e.g., communication, safety, ux, tooling, coding, macos"},
                "title": {"type": "string", "description": "Short unique label for this memory"},
                "rule_text": {
                    "type": "string",
                    "description": "Calibrated behavioral or preventive rule anchored to concrete context/scale.",
                },
                "applicability": {
                    "type": "string",
                    "description": "When/where this rule applies.",
                },
                "non_goals": {
                    "type": "string",
                    "description": "When NOT to over-apply this rule (prevents over-generalization).",
                },
                "root_cause": {
                    "type": "string",
                    "description": "For mistake_lesson: earliest technical root cause of the failure class.",
                },
                "verification_check": {
                    "type": "string",
                    "description": "For mistake_lesson: fast check or assertion proving this mistake won't recur.",
                },
                "scope": {
                    "type": "string",
                    "default": "global",
                    "description": "'global' or 'project:/absolute/path'.",
                },
                "confidence": {"type": "number", "default": 0.85, "minimum": 0.0, "maximum": 1.0},
                "raw_feedback": {"type": "string", "description": "Exact user quote or failure symptom."},
                "conversation_id": {"type": "string", "description": "Current conversation UUID for provenance."},
                "task_type": {"type": "string", "description": "e.g., quick_question, setup, debugging, deep_research"},
                "supersedes_id": {"type": "integer", "description": "Optional prior memory ID to cleanly supersede."},
            },
        },
    },
    {
        "name": "memory_search",
        "description": "Search active memories using BM25 full-text search across rules, applicability, and categories.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "default": "all"},
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 25},
            },
        },
    },
    {
        "name": "memory_profile",
        "description": "Return the active synthesized user profile ordered by precedence (policies, calibrated preferences, mistake lessons, workspace facts).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "default": "", "description": "Optional workspace absolute path."},
            },
        },
    },
    {
        "name": "memory_supersede",
        "description": (
            "Evolve or correct an existing memory with an evidence-preserving audit trail "
            "(old rule -> amendment_reason -> new rule)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["old_id", "rule_text", "applicability", "amendment_reason"],
            "properties": {
                "old_id": {"type": "integer"},
                "title": {"type": "string"},
                "rule_text": {"type": "string"},
                "applicability": {"type": "string"},
                "amendment_reason": {
                    "type": "string",
                    "description": "Concrete evidence of why the prior rule was wrong, incomplete, or superseded.",
                },
                "non_goals": {"type": "string", "default": ""},
                "raw_feedback": {"type": "string", "default": ""},
                "conversation_id": {"type": "string", "default": ""},
                "confidence": {"type": "number", "default": 0.9},
            },
        },
    },
    {
        "name": "memory_forget",
        "description": "Archive/remove a memory by ID.",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {
                "memory_id": {"type": "integer"},
            },
        },
    },
]


def _handle_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "memory_inspect_recent_context":
        return store.inspect_transcript_context(
            transcript_path=args.get("transcript_path"),
            conversation_id=args.get("conversation_id", ""),
            turns=int(args.get("turns", 3)),
        )
    if name == "memory_record_feedback":
        return store.record_memory(
            kind=args["kind"],
            category=args["category"],
            title=args["title"],
            rule_text=args["rule_text"],
            applicability=args["applicability"],
            non_goals=args.get("non_goals", ""),
            root_cause=args.get("root_cause", ""),
            verification_check=args.get("verification_check", ""),
            scope=args.get("scope", "global"),
            confidence=float(args.get("confidence", 0.85)),
            raw_feedback=args.get("raw_feedback", ""),
            conversation_id=args.get("conversation_id", ""),
            task_type=args.get("task_type", ""),
            supersedes_id=args.get("supersedes_id"),
        )
    if name == "memory_search":
        return store.search_memories(
            query=args["query"],
            scope=args.get("scope", "all"),
            limit=int(args.get("limit", 8)),
        )
    if name == "memory_profile":
        return store.get_profile(workspace=args.get("workspace", ""))
    if name == "memory_supersede":
        return store.supersede_memory(
            old_id=int(args["old_id"]),
            title=args.get("title"),
            rule_text=args["rule_text"],
            applicability=args["applicability"],
            amendment_reason=args["amendment_reason"],
            non_goals=args.get("non_goals", ""),
            raw_feedback=args.get("raw_feedback", ""),
            conversation_id=args.get("conversation_id", ""),
            confidence=float(args.get("confidence", 0.9)),
        )
    if name == "memory_forget":
        return store.forget_memory(memory_id=int(args["memory_id"]))
    raise ValueError(f"Unknown tool: {name}")


def _write(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if req_id is None:
            continue

        try:
            if method == "initialize":
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": PROTOCOL_VERSION,
                            "capabilities": {"tools": {}},
                            "serverInfo": SERVER_INFO,
                        },
                    }
                )
            elif method == "ping":
                _write({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "tools/list":
                _write({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                tname = params.get("name", "")
                targs = params.get("arguments") or {}
                data = _handle_tool(tname, targs)
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                            "isError": False,
                        },
                    }
                )
            else:
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }
                )
        except Exception as exc:
            if method == "tools/call":
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Error: {exc}"}],
                            "isError": True,
                        },
                    }
                )
            else:
                _write(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                )


if __name__ == "__main__":
    main()

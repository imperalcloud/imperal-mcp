"""Block 6 tests: universal usage extraction from Claude JSONL transcript & MCP spool hooks."""
from __future__ import annotations

import json

from imperal_mcp import hooks


def test_extract_transcript_usage_deduplicates_streaming_messages(tmp_path):
    transcript = tmp_path / "session.jsonl"
    rows = [
        {
            "type": "user",
            "message": {"role": "user", "content": "Fix the auth bug"},
        },
        # Streaming chunk 1 of msg_1
        {
            "type": "assistant",
            "message": {
                "id": "msg_1",
                "usage": {
                    "input_tokens": 1000,
                    "cache_read_input_tokens": 5000,
                    "cache_creation_input_tokens": 400,
                    "output_tokens": 50,
                },
                "content": [{"type": "tool_use", "id": "tu_1", "name": "Read"}],
            },
        },
        # Final chunk of SAME msg_1 (higher output_tokens, same tool_use id) -> must NOT double-count!
        {
            "type": "assistant",
            "message": {
                "id": "msg_1",
                "usage": {
                    "input_tokens": 1000,
                    "cache_read_input_tokens": 5000,
                    "cache_creation_input_tokens": 400,
                    "output_tokens": 200,
                },
                "content": [{"type": "tool_use", "id": "tu_1", "name": "Read"}],
            },
            "costUSD": 0.012,
        },
        # Tool result message from user -> must NOT increment user prompt turns
        {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}]},
        },
        # Second assistant message
        {
            "type": "assistant",
            "message": {
                "id": "msg_2",
                "usage": {
                    "input_tokens": 500,
                    "cache_read_input_tokens": 7000,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 300,
                },
                "content": [
                    {"type": "tool_use", "id": "tu_2", "name": "Edit"},
                    {"type": "text", "text": "Done."},
                ],
            },
            "costUSD": 0.008,
        },
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    got = hooks.extract_transcript_usage(str(transcript))
    assert got["steps"] == 2
    assert got["tool_calls"] == 2
    assert got["turns"] == 1
    assert got["cache_read"] == 12000
    assert got["cache_write"] == 400
    assert got["input_tokens"] == 1500 + 12000 + 400
    assert got["output_tokens"] == 500
    assert got["tokens"] == got["input_tokens"] + 500
    assert got["cost_usd"] == 0.02


def test_collect_session_usage_monotonic_and_sent_in_hooks(tmp_path, monkeypatch):
    monkeypatch.setenv("IMPERAL_MCP_SPOOL", str(tmp_path / "spool"))
    transcript = tmp_path / "claude.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "usage": {
                        "input_tokens": 200,
                        "cache_read_input_tokens": 800,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 150,
                    },
                    "content": [{"type": "tool_use", "id": "t1", "name": "Bash"}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    spool = hooks.Spool("sess-usage-1")
    u1 = hooks.collect_session_usage(
        spool,
        {"transcript_path": str(transcript)},
        step=1,
        delta_tool_calls=2,
        delta_worked_ms=3400,
        delta_turns=1,
    )
    assert u1["steps"] == 1
    assert u1["tool_calls"] == 2  # max(spool=2, transcript=1)
    assert u1["turns"] == 1
    assert u1["input_tokens"] == 1100
    assert u1["cache_read"] == 800
    assert u1["cache_write"] == 100
    assert u1["output_tokens"] == 150
    assert u1["tokens"] == 1250
    assert u1["worked_ms"] == 3400
    assert u1["byollm"] is True
    assert u1["source"] == "external"

    # Second call without transcript_path must NOT regress token counters
    u2 = hooks.collect_session_usage(
        spool,
        {},
        step=2,
        delta_tool_calls=1,
        delta_worked_ms=1600,
    )
    assert u2["steps"] == 2
    assert u2["tool_calls"] == 3
    assert u2["tokens"] == 1250
    assert u2["worked_ms"] == 5000

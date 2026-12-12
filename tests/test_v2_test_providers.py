"""The test-only providers: dry (no model) and claude_cli (local CLI as the model, structured output)."""

from __future__ import annotations

import json
import subprocess

from teammembench.v2.providers import ClaudeCliProvider, DryProvider, TEST_ONLY_VENDORS, make_provider

TOOLS = [{"name": "read_file", "description": "Read a file",
          "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}]


def test_dry_answers_done_at_once():
    p = make_provider("dry:x")
    assert isinstance(p, DryProvider) and p.vendor in TEST_ONLY_VENDORS
    t = p.complete("s", [{"role": "user", "text": "go"}], TOOLS)
    assert t.tool_calls == []


def test_cli_render_and_parse(monkeypatch):
    msgs = [{"role": "user", "text": "Read notes.txt"},
            {"role": "assistant", "text": "reading", "tool_calls": [{"id": "c1", "name": "read_file", "args": {"path": "notes.txt"}}]},
            {"role": "tool", "results": [{"id": "c1", "name": "read_file", "content": "blue harbour"}]}]
    prompt = ClaudeCliProvider.render(msgs, TOOLS)
    assert "read_file" in prompt and "blue harbour" in prompt and "tool_calls" in prompt
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        out = {"is_error": False, "total_cost_usd": 0.001,
               "usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50, "output_tokens": 7},
               "structured_output": {"text": "first line is blue harbour", "tool_calls": []}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    p = ClaudeCliProvider("small", binary="claude")
    t = p.complete("system text", msgs, TOOLS)
    assert t.text.startswith("first line") and t.tool_calls == []
    assert (t.input_tokens, t.cached_input_tokens, t.cache_write_tokens, t.output_tokens) == (155, 100, 50, 7)
    assert t.raw["test_only"] is True
    cmd = seen["cmd"]
    for flag in ("--tools", "--strict-mcp-config", "--no-session-persistence", "--json-schema", "--setting-sources"):
        assert flag in cmd
    assert seen["input"] == ClaudeCliProvider.render(msgs, TOOLS)  # prompt goes on stdin, never on the command line

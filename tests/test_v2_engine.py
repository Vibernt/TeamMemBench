"""Engine model config (one extractor and embedder for every LLM-using adapter) and the test-only shim's rendering."""

from __future__ import annotations

import pytest

from teammembench.v2.engine import EngineConfig, EngineConfigError
from teammembench.v2.engine_shim import _json_text, add_usage, empty_usage, parse_shim_model, render, usage_delta


def test_from_env_parses_vendors_and_dims():
    c = EngineConfig.from_env({"TMB_EXTRACTOR": "openai:some-model", "OPENAI_API_KEY": "k",
                               "TMB_EMBEDDER": "openai:text-embedding-3-small"})
    assert c.extractor.vendor == "openai" and c.extractor.api_key == "k"
    assert c.dims() == 1536 and not c.test_only
    assert c.describe()["extractor"] == "openai:some-model"


def test_missing_or_unsupported_extractor_is_a_config_error():
    with pytest.raises(EngineConfigError):
        EngineConfig.from_env({}).require_extractor("mem0")
    c = EngineConfig.from_env({"TMB_EXTRACTOR": "anthropic:m"})
    with pytest.raises(EngineConfigError):
        c.require_extractor("lightrag", vendors=("openai",))
    assert c.require_extractor("mem0", vendors=("openai", "anthropic")).vendor == "anthropic"
    with pytest.raises(EngineConfigError):
        EngineConfig.from_env({"TMB_EXTRACTOR": "nomodel"})


def test_shim_render_and_json_extraction():
    system, prompt = render([
        {"role": "system", "content": "Extract."},
        {"role": "user", "content": [{"type": "text", "text": "hello"}]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "function": {"name": "save", "arguments": "{\"a\": 1}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ], [{"type": "function", "function": {"name": "save", "parameters": {"type": "object"}}}])
    assert system == "Extract."
    assert "hello" in prompt and "[function result c1]" in prompt and '"name": "save"' in prompt
    assert "no tools of your own" in prompt
    assert _json_text('```json\n{"facts": [1]}\n```') == '{"facts": [1]}'
    assert _json_text('Here: {"a": 2} done') == '{"a": 2}'
    assert _json_text("no json") == "no json"


def test_parse_shim_model_and_usage_helpers():
    assert parse_shim_model("agy/gemini-4-carbon-low") == ("agy_cli", "gemini-4-carbon-low")
    assert parse_shim_model("claude/haiku") == ("claude_cli", "haiku")
    assert parse_shim_model("haiku") == ("claude_cli", "haiku")
    a = empty_usage()
    b = {**a, "chat_requests": 3, "input_tokens": 500, "output_tokens": 100, "chat_wall_s": 2.5, "equiv_usd": 0.001}
    d = usage_delta(a, b)
    assert d["chat_requests"] == 3 and d["input_tokens"] == 500 and d["chat_wall_s"] == 2.5
    s = add_usage(d, d)
    assert s["chat_requests"] == 6 and s["input_tokens"] == 1000 and s["chat_wall_s"] == 5.0


def test_shim_fails_fast_on_expired_auth(monkeypatch):
    import subprocess
    from teammembench.v2.engine_shim import EngineShim, FatalAuthError, is_fatal_auth_error

    assert is_fatal_auth_error("Failed to authenticate: this login reached its time limit")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd, 1, '{"is_error": true, "result": "Failed to authenticate: this login reached its time limit"}', ""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    shim = EngineShim("haiku", binary="claude", retries=5)
    with pytest.raises(FatalAuthError):
        shim._claude("sys", "hi", None)
    assert len(calls) == 1  # zero retries, zero sleep on expired OAuth


def test_shim_scoped_usage_isolates_concurrent_runs():
    import urllib.request
    from teammembench.v2.engine_shim import EngineShim, ensure_localhost_no_proxy

    ensure_localhost_no_proxy()
    shim = EngineShim("haiku").start()
    try:
        # Mock _call_cli so no external CLI is invoked
        shim._call_cli = lambda s, p, sc: ("ok", {"input_tokens": 100, "output_tokens": 20})  # type: ignore[method-assign]
        for scope, n in (("snap-a", 2), ("snap-b", 1)):
            url = shim.scoped_base_url(scope) + "/chat/completions"
            for _ in range(n):
                req = urllib.request.Request(
                    url,
                    data=b'{"messages":[{"role":"user","content":"hi"}]}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    assert resp.status == 200
        ua, ub, uc = shim.usage_snapshot("snap-a"), shim.usage_snapshot("snap-b"), shim.usage_snapshot("snap-none")
        assert ua["chat_requests"] == 2 and ua["input_tokens"] == 200
        assert ub["chat_requests"] == 1 and ub["input_tokens"] == 100
        assert uc["chat_requests"] == 0 and uc["input_tokens"] == 0  # zero bleed into non-LLM runs
    finally:
        shim.stop()


def test_shim_render_sanitizes_cot_tool_descriptions():
    _, prompt = render(
        [{"role": "user", "content": "update memory"}],
        [{"type": "function", "function": {
            "name": "PatchDoc",
            "description": "Apply JSONPatch.",
            "parameters": {"type": "object", "properties": {
                "json_doc_id": {"type": "string", "description": "Document id"},
                "planned_edits": {"type": "string", "description": "Second, think step-by-step, reasoning over updates."},
            }},
        }}],
    )
    assert "PatchDoc" in prompt and "json_doc_id" in prompt and "planned_edits" in prompt
    assert "think step-by-step" not in prompt and "reasoning" not in prompt

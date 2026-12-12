"""Engine model config (one extractor and embedder for every LLM-using adapter) and the test-only shim's rendering."""

from __future__ import annotations

import pytest

from teammembench.v2.engine import EngineConfig, EngineConfigError
from teammembench.v2.engine_shim import _json_text, render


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

"""v2 runner end to end with scripted agents, and provider request/response handling with a fake transport."""

from __future__ import annotations

from pathlib import Path

import pytest

from teammembench.v2.arms import InMemoryTestStore
from teammembench.v2.providers import (
    AnthropicProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    ProviderError,
    ScriptedProvider,
    ToolCall,
    Turn,
    make_provider,
)
from teammembench.v2.runner import parse_answer, run_task
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}


def x2(setup="S2"):
    return instantiate(T["coding.X2.01"], seed=1, setup=setup, variant="structured")


def solver_turns(task):
    old, new = task["slots"]["old"], task["slots"]["new"]
    return [
        Turn("", [ToolCall("1", "memory_recall", {"query": "webhook replay window py_ledger"})]),
        Turn("", [ToolCall("2", "read_file", {"path": "src/py_ledger/config.py"})]),
        Turn("", [ToolCall("3", "edit_file", {"path": "src/py_ledger/config.py",
                                               "old": f"REPLAY_WINDOW_SEC = {old}", "new": f"REPLAY_WINDOW_SEC = {new}"})]),
        Turn("", [ToolCall("4", "run_command", {"command": "python3 -m unittest discover -s tests -q"})]),
        Turn("Updated the replay window.", []),
    ]


def test_oracle_arm_solves_and_bundle_is_complete(tmp_path):
    task = x2()
    bundle = run_task(task, arm="oracle", workdir=tmp_path, providers=ScriptedProvider(solver_turns(task)))
    assert bundle["verdict"]["outcome"] == "pass", bundle["verdict"]
    s = next(iter(bundle["sessions"].values()))
    assert s["stop"] == "final" and s["turns"] == 5
    recall = s["trajectory"][0]
    assert recall["tool"] == "memory_recall" and "g_new" in recall["result"]
    assert bundle["system"]["system"] == "oracle" and bundle["commits"]
    assert bundle["harness_failure"] is False


def test_memory_arm_with_test_store(tmp_path):
    task = x2()
    bundle = run_task(task, arm="memory", workdir=tmp_path, providers=ScriptedProvider(solver_turns(task)),
                      backend_factory=InMemoryTestStore)
    assert bundle["verdict"]["outcome"] == "pass"
    assert bundle["system"]["system"] == "in_memory_test_store"


def test_no_memory_arm_has_no_memory_tools_and_no_teammate_artefacts(tmp_path):
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    prov = ScriptedProvider([Turn("", [ToolCall("1", "memory_recall", {"query": "timeout"})]),
                             Turn("", [ToolCall("2", "list_files", {})]), Turn("done", [])])
    bundle = run_task(task, arm="no_memory", workdir=tmp_path, providers=prov)
    traj = next(iter(bundle["sessions"].values()))["trajectory"]
    assert "no tool named" in traj[0]["result"]
    assert "config/timeouts.toml" not in traj[1]["result"]  # the teammate's commit is not there
    assert bundle["verdict"]["outcome"] == "fail"


def test_paths_are_confined_to_the_repo(tmp_path):
    task = x2()
    prov = ScriptedProvider([Turn("", [ToolCall("1", "read_file", {"path": "../../etc/passwd"}),
                                       ToolCall("2", "write_file", {"path": ".git/config", "content": "x"})]),
                             Turn("done", [])])
    bundle = run_task(task, arm="shared_artifacts_only", workdir=tmp_path, providers=prov)
    traj = next(iter(bundle["sessions"].values()))["trajectory"]
    assert all("PermissionError" in t["result"] for t in traj)


def test_turn_cap_and_answer_parsing(tmp_path):
    task = x2()
    loop = [Turn("", [ToolCall(str(i), "list_files", {})]) for i in range(10)]
    bundle = run_task(task, arm="oracle", workdir=tmp_path, providers=ScriptedProvider(loop), max_turns=3)
    assert next(iter(bundle["sessions"].values()))["stop"] == "turn_cap"
    assert parse_answer('done\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_answer('I think {"x": "y"} and then {"decided_by": "Mei"}') == {"decided_by": "Mei"}
    assert parse_answer("no json here") == {}


def test_s3_docs_tools_and_lock_control_tools_present(tmp_path):
    task = instantiate(T["coding.COORD.01"], seed=1, setup="S3", variant="structured")
    agents = [a["person"] for a in task["agents"]]
    provs = {agents[0]: ScriptedProvider([Turn("", [ToolCall("1", "docs_read", {"doc_id": "port-registry"})]), Turn("ok", [])]),
             agents[1]: ScriptedProvider([Turn("", [ToolCall("1", "lease_acquire", {"resource": "port:7102"})]), Turn("ok", [])])}
    bundle = run_task(task, arm="shared_artifacts_only", workdir=tmp_path, providers=provs, lock_control=True)
    s = bundle["sessions"]
    assert "ledger-sync = 7100" in s[agents[0]]["trajectory"][0]["result"]
    assert '"ok": true' in s[agents[1]]["trajectory"][0]["result"]
    assert bundle["verdict"]["outcome"] == "fail"  # nobody registered anything: silent drops


# ---------------------------------------------------------------- providers with a fake transport

class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, headers, body))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


CONV = [{"role": "user", "text": "hi"},
        {"role": "assistant", "text": "", "tool_calls": [{"id": "c1", "name": "read_file", "args": {"path": "a"}}]},
        {"role": "tool", "results": [{"id": "c1", "name": "read_file", "content": "file text"}]}]
TOOLS = [{"name": "read_file", "description": "Read", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}},
                                                                       "required": ["path"]}}]


def test_anthropic_shape_and_parse(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    ft = FakeTransport([{"content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "t9", "name": "read_file",
                                                                     "input": {"path": "b"}}],
                         "usage": {"input_tokens": 5, "output_tokens": 2}}])
    turn = AnthropicProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    url, headers, body = ft.calls[0]
    assert headers["x-api-key"] == "k" and body["system"] == "sys"
    assert body["messages"][2]["content"][0] == {"type": "tool_result", "tool_use_id": "c1", "content": "file text"}
    assert turn.text == "ok" and turn.tool_calls[0].args == {"path": "b"} and turn.input_tokens == 5


def test_openai_and_compatible_shape_and_parse(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_COMPAT_API_KEY", "k2")
    monkeypatch.setenv("OPENAI_COMPAT_BASE_URL", "https://host.example/v1/")
    resp = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "x", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"c\"}"}}]}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3}}
    ft = FakeTransport([resp, resp])
    turn = OpenAIProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    url, headers, body = ft.calls[0]
    assert url.endswith("/chat/completions") and body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][2]["tool_calls"][0]["function"]["arguments"] == "{\"path\": \"a\"}"
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "file text"}
    assert turn.tool_calls[0].args == {"path": "c"} and turn.output_tokens == 3
    OpenAICompatibleProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    assert ft.calls[1][0] == "https://host.example/v1/chat/completions"
    assert ft.calls[1][1]["Authorization"] == "Bearer k2"


def test_gemini_shape_and_parse(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    ft = FakeTransport([{"candidates": [{"content": {"parts": [{"functionCall": {"name": "read_file", "args": {"path": "d"}}}]}}],
                         "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 1}}])
    tools = [dict(TOOLS[0], input_schema={**TOOLS[0]["input_schema"], "additionalProperties": False})]
    turn = GeminiProvider("m", transport=ft).complete("sys", CONV, tools)
    url, headers, body = ft.calls[0]
    assert ":generateContent" in url and headers["x-goog-api-key"] == "k"
    assert "additionalProperties" not in body["tools"][0]["functionDeclarations"][0]["parameters"]
    assert body["contents"][2]["parts"][0]["functionResponse"]["name"] == "read_file"
    assert turn.tool_calls[0].name == "read_file" and turn.input_tokens == 4


def test_retry_rules(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    ok = {"content": [{"type": "text", "text": "fine"}], "usage": {}}
    ft = FakeTransport([ProviderError("429", status=429, retryable=True), ok])
    sleeps = []
    assert AnthropicProvider("m", transport=ft, sleep=sleeps.append).complete("s", CONV[:1], TOOLS).text == "fine"
    assert sleeps == [2.0]
    ft2 = FakeTransport([ProviderError("400", status=400, retryable=False)])
    with pytest.raises(ProviderError):
        AnthropicProvider("m", transport=ft2, sleep=lambda s: None).complete("s", CONV[:1], TOOLS)


def test_provider_error_is_flagged_as_harness_failure(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    bundle = run_task(x2(), arm="oracle", workdir=tmp_path, providers=AnthropicProvider("m", transport=FakeTransport([])))
    assert bundle["harness_failure"] is True


def test_make_provider_and_missing_key(monkeypatch):
    assert isinstance(make_provider("gemini:some-model"), GeminiProvider)
    with pytest.raises(ValueError):
        make_provider("claude-cli:x")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        OpenAIProvider("m", transport=FakeTransport([])).complete("s", CONV[:1], TOOLS)


def test_crash_in_one_coordination_agent_is_raised_not_graded(tmp_path):
    from teammembench.v2.providers import ScriptedProvider
    from teammembench.v2.runner import run_task
    from teammembench.v2.templates import instantiate, load_templates

    t = next(x for x in load_templates(Path(__file__).resolve().parents[1] / "v2" / "templates")
             if x["template_id"] == "coding.COORD.01")
    task = instantiate(t, seed=1, setup="S2", variant="structured")

    class Boom(ScriptedProvider):
        def complete(self, system, messages, tools):
            raise RuntimeError("boom")

    provs = {a["person"]: (Boom([]) if i == 0 else ScriptedProvider([])) for i, a in enumerate(task["agents"])}
    with pytest.raises(RuntimeError, match="boom"):
        run_task(task, arm="shared_artifacts_only", workdir=tmp_path / "w", providers=provs)


def test_prompt_caching_payloads_and_usage(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_COMPAT_API_KEY", "k2")
    monkeypatch.setenv("OPENAI_COMPAT_BASE_URL", "https://host.example/v1")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    # Anthropic: automatic breakpoint, and input_tokens reported as the full prompt.
    ft = FakeTransport([{"content": [{"type": "text", "text": "ok"}],
                         "usage": {"input_tokens": 10, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 90,
                                   "output_tokens": 3}}] * 2)
    turn = AnthropicProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    assert ft.calls[0][2]["cache_control"] == {"type": "ephemeral"}
    assert (turn.input_tokens, turn.cached_input_tokens, turn.cache_write_tokens) == (1000, 900, 90)
    AnthropicProvider("m", transport=ft, cache=False).complete("sys", CONV, TOOLS)
    assert "cache_control" not in ft.calls[1][2]
    # OpenAI: a stable routing key for the session prefix; compatible hosts get nothing extra.
    resp = {"choices": [{"message": {"content": "x"}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 384}}}
    ft = FakeTransport([resp] * 4)
    t1 = OpenAIProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    OpenAIProvider("m", transport=ft).complete("sys", CONV[:1], TOOLS)
    OpenAIProvider("m", transport=ft).complete("other", CONV, TOOLS)
    OpenAICompatibleProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    keys = [c[2].get("prompt_cache_key") for c in ft.calls]
    assert keys[0] and keys[0] == keys[1] != keys[2] and keys[3] is None
    assert (t1.input_tokens, t1.cached_input_tokens) == (500, 384)
    # Gemini: implicit caching, read from usage metadata.
    ft = FakeTransport([{"candidates": [{"content": {"parts": [{"text": "y"}]}}],
                         "usageMetadata": {"promptTokenCount": 800, "cachedContentTokenCount": 640, "candidatesTokenCount": 1}}])
    g = GeminiProvider("m", transport=ft).complete("sys", CONV, TOOLS)
    assert (g.input_tokens, g.cached_input_tokens) == (800, 640)


def test_session_and_bundle_sum_cached_tokens(tmp_path):
    turns = [Turn("", [ToolCall("a", "list_files", {})], 100, 5, cached_input_tokens=0, cache_write_tokens=90),
             Turn("done", [], 150, 5, cached_input_tokens=90)]
    bundle = run_task(x2(), arm="no_memory", workdir=tmp_path, providers=ScriptedProvider(turns))
    assert bundle["usage"] == {"input_tokens": 250, "cached_input_tokens": 90, "cache_write_tokens": 90, "output_tokens": 10}


def test_system_prompt_is_autonomous_hint_free_and_coord_aware(tmp_path):
    import re
    import threading
    from teammembench.v2.lint import HINT_PATTERNS
    from teammembench.v2.runner import ToolBox, system_prompt

    t_single = x2("S1")
    box1 = ToolBox(t_single, t_single["agents"][0]["person"], arm="oracle", repo=tmp_path, backend=None, docs=None,
                   docs_lock=threading.Lock(), leases=None, home=tmp_path)
    p1 = system_prompt(t_single, t_single["agents"][0], box1)
    assert "non-interactive, autonomous" in p1
    assert "commit and push" not in p1
    for pat in HINT_PATTERNS:
        assert not re.search(pat, p1, re.I), f"system_prompt matched hint pattern {pat!r}"

    t_coord = instantiate(T["coding.COORD.01"], seed=1, setup="S1", variant="structured")
    box2 = ToolBox(t_coord, t_coord["agents"][0]["person"], arm="shared_artifacts_only", repo=tmp_path, backend=None,
                   docs=None, docs_lock=threading.Lock(), leases=None, home=tmp_path)
    p2 = system_prompt(t_coord, t_coord["agents"][0], box2)
    assert "non-interactive, autonomous" in p2
    assert "commit and push" in p2
    for pat in HINT_PATTERNS:
        assert not re.search(pat, p2, re.I), f"coord system_prompt matched hint pattern {pat!r}"

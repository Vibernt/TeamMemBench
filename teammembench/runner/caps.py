"""Unified turn, token, wall-clock, latency, and 3-bucket cost accounting across all memory backends."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from typing import Any


# Published list API rates (USD per 1M tokens) used to compute deterministic
# Bucket-3 Published-Rate Equivalent Agent $ even on $0 local OAuth runs.
PUBLISHED_MODEL_RATES_PER_MTOK: dict[str, dict[str, float]] = {
    # Anthropic Claude family
    "claude-haiku-5-5": {"in": 1.00, "cache_read": 0.10, "out": 5.00},
    "claude-haiku-4-5": {"in": 1.00, "cache_read": 0.10, "out": 5.00},
    "claude-sonnet-5-5": {"in": 3.00, "cache_read": 0.30, "out": 15.00},
    "claude-sonnet-4-5": {"in": 3.00, "cache_read": 0.30, "out": 15.00},
    "claude-opus-5-5": {"in": 5.00, "cache_read": 0.50, "out": 25.00},
    "claude-opus-4-6": {"in": 5.00, "cache_read": 0.50, "out": 25.00},
    "claude-opus-4-5": {"in": 5.00, "cache_read": 0.50, "out": 25.00},
    # OpenAI GPT / Codex family
    "gpt-5.6-luna": {"in": 0.25, "cache_read": 0.025, "out": 2.00},
    "gpt-5.6-terra": {"in": 2.50, "cache_read": 0.25, "out": 15.00},
    "gpt-6-luna": {"in": 2.50, "cache_read": 0.25, "out": 15.00},
    "gpt-5.4": {"in": 2.50, "cache_read": 0.25, "out": 15.00},
    "gpt-5-mini": {"in": 0.25, "cache_read": 0.025, "out": 2.00},
    "gpt-4.1-mini": {"in": 0.40, "cache_read": 0.10, "out": 1.60},
    "gpt-4o-mini": {"in": 0.15, "cache_read": 0.075, "out": 0.60},
    # Google Gemini / Antigravity family
    "gemini-4-hydrogen": {"in": 0.15, "cache_read": 0.0375, "out": 0.60},
    "gemini-4-carbon": {"in": 0.30, "cache_read": 0.075, "out": 2.50},
    "gemini-4-neon": {"in": 1.25, "cache_read": 0.3125, "out": 10.00},
    "gemini-2.5-flash": {"in": 0.30, "cache_read": 0.075, "out": 2.50},
    "gemini-2.5-pro": {"in": 1.25, "cache_read": 0.3125, "out": 10.00},
    # Deterministic zero-cost test reference
    "scripted-reference": {"in": 0.0, "cache_read": 0.0, "out": 0.0},
}


def lookup_published_model_rate(model: str) -> dict[str, float]:
    """Return published USD/1M token rates (`in`, `cache_read`, `out`) for `model`."""
    m = (model or "").strip().lower()
    if not m:
        return {"in": 0.0, "cache_read": 0.0, "out": 0.0}
    if m in PUBLISHED_MODEL_RATES_PER_MTOK:
        return dict(PUBLISHED_MODEL_RATES_PER_MTOK[m])
    # Longest-prefix match handles dated/effort suffixes like `gemini-4-carbon-high` or `claude-opus-5-5-high`
    for prefix in sorted(PUBLISHED_MODEL_RATES_PER_MTOK.keys(), key=len, reverse=True):
        if m.startswith(prefix):
            return dict(PUBLISHED_MODEL_RATES_PER_MTOK[prefix])
    if "opus" in m:
        return {"in": 5.00, "cache_read": 0.50, "out": 25.00}
    if "sonnet" in m:
        return {"in": 3.00, "cache_read": 0.30, "out": 15.00}
    if "haiku" in m:
        return {"in": 1.00, "cache_read": 0.10, "out": 5.00}
    if "mini" in m or "flash" in m or "nano" in m or "carbon" in m or "hydrogen" in m:
        return {"in": 0.30, "cache_read": 0.075, "out": 2.50}
    return {"in": 2.50, "cache_read": 0.25, "out": 15.00}


def estimate_published_agent_cost_usd(
    model: str,
    tokens_in: int,
    tokens_cache: int,
    tokens_out: int,
) -> float:
    """Compute deterministic Published-Rate Equivalent Agent $ from token counts."""
    rates = lookup_published_model_rate(model)
    cost = (
        (max(0, int(tokens_in)) / 1_000_000.0) * rates["in"]
        + (max(0, int(tokens_cache)) / 1_000_000.0) * rates["cache_read"]
        + (max(0, int(tokens_out)) / 1_000_000.0) * rates["out"]
    )
    return round(cost, 8)


def infer_model_tier(model: str, explicit_tier: str | None = None) -> str:
    """Classify a model ID into `small`, `medium`, or `large` (unless explicitly overridden)."""
    if explicit_tier and explicit_tier.strip().lower() in ("small", "medium", "large"):
        return explicit_tier.strip().lower()
    m = (model or "").strip().lower()
    if "scripted" in m:
        return "small"
    if any(tok in m for tok in ("opus", "gpt-6", "gpt-5.4", "terra", "neon", "-pro", "o1", "o3", "large")):
        return "large"
    if any(tok in m for tok in ("sonnet", "medium")):
        return "medium"
    if any(tok in m for tok in ("haiku", "mini", "nano", "flash", "carbon", "hydrogen", "luna", "small", "lite")):
        return "small"
    return "medium"


def infer_deployment_mode(adapter_info: dict[str, Any] | None, override: str | None = None) -> str:
    """Return human-readable deployment mode: `Local (In-Process / Localhost)` vs `Cloud (Live Hosted API)`."""
    if override:
        ov = override.strip().lower()
        if ov == "local":
            return "Local (In-Process / Localhost)"
        if ov == "cloud":
            return "Cloud (Live Hosted API)"
    info = adapter_info or {}
    declared = str(info.get("deployment_mode") or "").strip().lower()
    if declared in ("cloud", "hosted", "cloud (live hosted api)"):
        return "Cloud (Live Hosted API)"
    if declared in ("local", "in_process", "localhost", "local (in-process / localhost)"):
        return "Local (In-Process / Localhost)"
    endpoint = str(info.get("endpoint") or info.get("base_url") or "").strip().lower()
    if endpoint:
        is_local = any(h in endpoint for h in ("127.0.0.1", "localhost", "[::1]", "in-process", "local"))
        return "Local (In-Process / Localhost)" if is_local else "Cloud (Live Hosted API)"
    aid = str(info.get("id") or "").strip().lower()
    if aid in ("supermemory", "mem0"):
        return "Cloud (Live Hosted API)"
    return "Local (In-Process / Localhost)"


def percentile(values: list[float], p: float) -> float | None:
    """Deterministic linear-interpolated percentile (p in [0, 100])."""
    if not values:
        return None
    s = sorted(float(v) for v in values)
    if len(s) == 1:
        return round(s[0], 3)
    k = (len(s) - 1) * (max(0.0, min(100.0, float(p))) / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return round(s[int(k)], 3)
    frac = k - lo
    return round(s[lo] + (s[hi] - s[lo]) * frac, 3)


@dataclass(frozen=True)
class Caps:
    """Per-session execution caps enforced identically across all backends."""

    turns: int = 40
    tokens: int = 400_000
    wall_s: float = 900.0

    def for_task(self, session_count: int) -> Caps:
        n = max(1, int(session_count))
        return Caps(turns=self.turns * n, tokens=self.tokens * n, wall_s=self.wall_s * n)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Usage:
    """Accumulated usage, split-latency, and 3-bucket cost telemetry for a session or task."""

    turns: int = 0
    tokens_in: int = 0
    tokens_cache: int = 0
    tokens_out: int = 0
    index_s: float = 0.0  # Upfront seed/ingest/indexing latency amortized per task (base_index_s + delta_index_s)
    base_index_s: float = 0.0  # Amortized one-time immutable base-snapshot / shared-org indexing time
    delta_index_s: float = 0.0  # Per-task clone + delta-record indexing time
    wall_s: float = 0.0  # Live agent session wall time
    memory_calls: int = 0
    memory_result_tokens: int = 0
    memory_writes_refused: int = 0
    memory_cost_usd: float = 0.0  # Bucket 1: Memory API $
    memory_internal_llm_usd: float = 0.0  # Bucket 2: Memory Internal LLM / Embedding $
    memory_internal_tokens: int = 0
    agent_cost_usd: float = 0.0  # Billed agent LLM $ ($0 on OAuth)
    agent_equiv_usd: float = 0.0  # Bucket 3: Published-Rate Equivalent Agent $
    memory_latencies_ms: list[float] = field(default_factory=list)
    server_exec_latencies_ms: list[float] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.tokens_in + self.tokens_cache + self.tokens_out

    def add(self, other: Usage) -> None:
        self.turns += other.turns
        self.tokens_in += other.tokens_in
        self.tokens_cache += other.tokens_cache
        self.tokens_out += other.tokens_out
        self.index_s += other.index_s
        self.base_index_s += other.base_index_s
        self.delta_index_s += other.delta_index_s
        self.wall_s += other.wall_s
        self.memory_calls += other.memory_calls
        self.memory_result_tokens += other.memory_result_tokens
        self.memory_writes_refused += other.memory_writes_refused
        self.memory_cost_usd = round(self.memory_cost_usd + other.memory_cost_usd, 8)
        self.memory_internal_llm_usd = round(self.memory_internal_llm_usd + other.memory_internal_llm_usd, 8)
        self.memory_internal_tokens += other.memory_internal_tokens
        self.agent_cost_usd = round(self.agent_cost_usd + other.agent_cost_usd, 8)
        self.agent_equiv_usd = round(self.agent_equiv_usd + other.agent_equiv_usd, 8)
        self.memory_latencies_ms.extend(other.memory_latencies_ms)
        self.server_exec_latencies_ms.extend(other.server_exec_latencies_ms)

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["total_tokens"] = self.total_tokens
        d["total_e2e_s"] = round(self.index_s + self.wall_s, 6)
        d["memory_latency_p50_ms"] = percentile(self.memory_latencies_ms, 50)
        d["memory_latency_p95_ms"] = percentile(self.memory_latencies_ms, 95)
        if self.server_exec_latencies_ms:
            d["server_exec_p50_ms"] = percentile(self.server_exec_latencies_ms, 50)
        return d


def estimate_tokens(text: str) -> int:
    """Canonical 4-byte-per-token estimator."""
    return (len(text.encode("utf-8")) + 3) // 4


@dataclass
class Accountant:
    """Enforces `min(session_caps, task_remaining)` uniformly across backends."""

    session_caps: Caps
    task_left: Caps
    usage: Usage = field(default_factory=Usage)
    pricing_per_mtok: dict[str, float] | None = None
    model_name: str = ""

    def limits(self) -> dict[str, float]:
        return {
            "turns": min(self.session_caps.turns, self.task_left.turns),
            "tokens": min(self.session_caps.tokens, self.task_left.tokens),
            "wall_s": min(self.session_caps.wall_s, self.task_left.wall_s),
        }

    def record_turn(
        self,
        *,
        tokens_in: int = 0,
        tokens_cache: int = 0,
        tokens_out: int = 0,
        turns_delta: int = 1,
        billed_cost_usd: float | None = None,
    ) -> None:
        self.usage.turns += max(1, int(turns_delta))
        self.usage.tokens_in += int(tokens_in)
        self.usage.tokens_cache += int(tokens_cache)
        self.usage.tokens_out += int(tokens_out)
        if billed_cost_usd is not None:
            self.usage.agent_cost_usd = round(self.usage.agent_cost_usd + float(billed_cost_usd), 8)
        elif self.pricing_per_mtok:
            in_cost = (tokens_in / 1_000_000.0) * float(self.pricing_per_mtok.get("in", 0.0))
            cache_cost = (tokens_cache / 1_000_000.0) * float(self.pricing_per_mtok.get("cache_read", 0.0))
            out_cost = (tokens_out / 1_000_000.0) * float(self.pricing_per_mtok.get("out", 0.0))
            self.usage.agent_cost_usd = round(self.usage.agent_cost_usd + in_cost + cache_cost + out_cost, 8)
        if self.model_name:
            eq = estimate_published_agent_cost_usd(self.model_name, int(tokens_in), int(tokens_cache), int(tokens_out))
            self.usage.agent_equiv_usd = round(self.usage.agent_equiv_usd + eq, 8)

    def record_memory_call(
        self,
        result_text: str,
        *,
        refused: bool = False,
        cost_usd: float = 0.0,
        internal_llm_usd: float = 0.0,
        internal_tokens: int = 0,
        latency_ms: float | None = None,
        server_exec_ms: float | None = None,
    ) -> None:
        self.usage.memory_calls += 1
        self.usage.memory_result_tokens += estimate_tokens(result_text)
        if refused:
            self.usage.memory_writes_refused += 1
        if cost_usd:
            self.usage.memory_cost_usd = round(self.usage.memory_cost_usd + cost_usd, 8)
        if internal_llm_usd:
            self.usage.memory_internal_llm_usd = round(self.usage.memory_internal_llm_usd + internal_llm_usd, 8)
        if internal_tokens:
            self.usage.memory_internal_tokens += int(internal_tokens)
        if latency_ms is not None and latency_ms >= 0:
            self.usage.memory_latencies_ms.append(round(float(latency_ms), 3))
        if server_exec_ms is not None and server_exec_ms >= 0:
            self.usage.server_exec_latencies_ms.append(round(float(server_exec_ms), 3))

    def set_wall(self, seconds: float) -> None:
        self.usage.wall_s = float(seconds)

    def exhausted(self) -> str | None:
        lim = self.limits()
        if self.usage.turns >= lim["turns"]:
            return "cap_turns"
        if self.usage.total_tokens >= lim["tokens"]:
            return "cap_tokens"
        if self.usage.wall_s >= lim["wall_s"]:
            return "cap_wall"
        return None


def remaining_caps(task_caps: Caps, spent: Usage) -> Caps:
    """Compute remaining task budget before starting the next session."""
    return Caps(
        turns=max(0, task_caps.turns - spent.turns),
        tokens=max(0, task_caps.tokens - spent.total_tokens),
        wall_s=max(0.0, task_caps.wall_s - spent.wall_s),
    )

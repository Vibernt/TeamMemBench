"""The memory engine's own model: one extractor LLM and one embedder for every LLM-using adapter (`ADAPTER_SPEC.md` §5).

Adapters read these settings instead of each choosing a model, so every system extracts with the same model
(preregistration D2). Configure with environment variables (or pass an `EngineConfig`):

    TMB_EXTRACTOR   vendor:model for the memory engine's LLM, e.g. `openai:<model>`, `anthropic:<model>`,
                    `openai_compat:<model>` (with OPENAI_COMPAT_BASE_URL and OPENAI_COMPAT_API_KEY), or
                    `cli_shim:default` or `cli_shim:<CLI model alias>` (TEST ONLY: the local Claude CLI behind an
                    OpenAI-compatible endpoint; `default` uses the CLI's own default model).
    TMB_EMBEDDER    vendor:model for embeddings, e.g. `openai:text-embedding-3-small`, `openai_compat:<model>`, or
                    `cli_shim:minilm` (TEST ONLY: local ONNX all-MiniLM-L6-v2, 384 dims). Empty: the system's default.
    TMB_EMBED_DIMS  embedding size when the embedder does not imply it.

`cli_shim` is never scored: the preregistration forbids a CLI shim for scored runs; `describe()` marks it `test_only`.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any

KNOWN_DIMS = {"text-embedding-3-small": 1536, "text-embedding-3-large": 3072, "text-embedding-ada-002": 1536,
              "minilm": 384, "all-MiniLM-L6-v2": 384}


class EngineConfigError(RuntimeError):
    """The engine model is missing or a vendor this adapter's system cannot use."""


@dataclass(frozen=True)
class Endpoint:
    """How to reach one model: vendor, model id, and for OpenAI-style vendors the base URL and key."""

    vendor: str
    model: str
    base_url: str | None = None
    api_key: str | None = None

    @property
    def openai_style(self) -> bool:
        return self.vendor in ("openai", "openai_compat", "cli_shim")


@dataclass(frozen=True)
class EngineConfig:
    extractor: Endpoint | None
    embedder: Endpoint | None
    embed_dims: int | None = None

    @property
    def test_only(self) -> bool:
        return any(e is not None and e.vendor == "cli_shim" for e in (self.extractor, self.embedder))

    def require_extractor(self, system: str, vendors: tuple[str, ...] = ("openai", "openai_compat", "cli_shim")) -> Endpoint:
        e = self.extractor
        if e is None:
            raise EngineConfigError(f"{system} needs an extractor model: set TMB_EXTRACTOR=vendor:model")
        if e.vendor not in vendors:
            raise EngineConfigError(f"{system} cannot use extractor vendor {e.vendor!r} (supported: {', '.join(vendors)})")
        return e

    def require_embedder(self, system: str, vendors: tuple[str, ...] = ("openai", "openai_compat", "cli_shim")) -> Endpoint:
        e = self.embedder
        if e is None:
            raise EngineConfigError(f"{system} needs an embedder: set TMB_EMBEDDER=vendor:model")
        if e.vendor not in vendors:
            raise EngineConfigError(f"{system} cannot use embedder vendor {e.vendor!r} (supported: {', '.join(vendors)})")
        return e

    def dims(self) -> int | None:
        if self.embed_dims:
            return self.embed_dims
        if self.embedder is not None:
            return KNOWN_DIMS.get(self.embedder.model)
        return None

    def extractor_vendor(self) -> str | None:
        if self.extractor is None:
            return None
        if self.extractor.vendor == "cli_shim":
            from teammembench.v2.engine_shim import parse_shim_model

            backend, _ = parse_shim_model(self.extractor.model)
            return backend
        return self.extractor.vendor

    def describe(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "extractor": f"{self.extractor.vendor}:{self.extractor.model}" if self.extractor else None,
            "extractor_vendor": self.extractor_vendor(),
            "embedder": f"{self.embedder.vendor}:{self.embedder.model}" if self.embedder else "system default",
            "embed_dims": self.dims(),
        }
        if self.test_only:
            d["test_only"] = True
            d["auth_mode"] = "oauth_local_cli"
        return d

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "EngineConfig":
        env = dict(os.environ if env is None else env)
        return cls(extractor=_endpoint(env.get("TMB_EXTRACTOR", ""), env, "chat"),
                   embedder=_endpoint(env.get("TMB_EMBEDDER", ""), env, "embed"),
                   embed_dims=int(env["TMB_EMBED_DIMS"]) if env.get("TMB_EMBED_DIMS") else None)


def _endpoint(spec: str, env: dict[str, str], kind: str) -> Endpoint | None:
    spec = spec.strip()
    if not spec:
        return None
    vendor, sep, model = spec.partition(":")
    if not sep or not model:
        raise EngineConfigError(f"engine model must be vendor:model, got {spec!r}")
    if vendor == "openai":
        return Endpoint(vendor, model, env.get("OPENAI_BASE_URL") or None, env.get("OPENAI_API_KEY"))
    if vendor == "openai_compat":
        return Endpoint(vendor, model, env.get("OPENAI_COMPAT_BASE_URL"), env.get("OPENAI_COMPAT_API_KEY") or "unused")
    if vendor == "anthropic":
        return Endpoint(vendor, model, None, env.get("ANTHROPIC_API_KEY"))
    if vendor == "gemini":
        return Endpoint(vendor, model, None, env.get("GEMINI_API_KEY"))
    if vendor == "cli_shim":
        from teammembench.v2.engine_shim import current_engine_scope, shared_shim

        shim = shared_shim(chat_model=model if kind == "chat" else None)
        return Endpoint(vendor, model, shim.scoped_base_url(current_engine_scope()), "sk-test-only-cli-shim")
    raise EngineConfigError(f"unknown engine vendor {vendor!r}")

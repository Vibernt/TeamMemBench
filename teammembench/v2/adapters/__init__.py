"""v2 adapters: real, pinned packages implementing `teammembench.v2.backend.MemoryBackendV2`.

Each module starts with its departures block (`v2/ADAPTER_SPEC.md` §8). Packages are imported lazily so the harness
loads without them.
"""

from __future__ import annotations

from typing import Callable

from teammembench.v2.backend import MemoryBackendV2


def factory(system: str) -> Callable[[], MemoryBackendV2]:
    if system == "ai_memory_book":
        from teammembench.v2.adapters.ai_memory_book import AIMemoryBookBackend

        return AIMemoryBookBackend
    if system == "chroma":
        from teammembench.v2.adapters.chroma import ChromaBackend

        return ChromaBackend
    if system == "flat_md_rg":
        from teammembench.v2.adapters.flat_md import FlatMdRgBackend

        return FlatMdRgBackend
    if system == "harness_auto_md":
        from teammembench.v2.adapters.flat_md import HarnessAutoMdBackend

        return HarnessAutoMdBackend
    if system == "plain_bm25":
        from teammembench.v2.adapters.plain_bm25 import PlainBm25Backend

        return PlainBm25Backend
    if system == "plain_bm25_flat":
        from teammembench.v2.adapters.plain_bm25 import PlainBm25FlatBackend

        return PlainBm25FlatBackend
    if system == "mem0":
        from teammembench.v2.adapters.mem0 import Mem0Backend

        return Mem0Backend
    if system == "langmem":
        from teammembench.v2.adapters.langmem import LangMemBackend

        return LangMemBackend
    if system == "lightrag":
        from teammembench.v2.adapters.lightrag import LightRagBackend

        return LightRagBackend
    if system == "graphiti":
        from teammembench.v2.adapters.graphiti import GraphitiBackend

        return GraphitiBackend
    if system == "graphrag":
        from teammembench.v2.adapters.graphrag import GraphRagBackend  # needs its own venv: see facility.example.toml

        return GraphRagBackend
    if system == "cognee":
        from teammembench.v2.adapters.cognee import CogneeBackend

        return CogneeBackend
    if system == "qmd":
        from teammembench.v2.adapters.qmd import QmdBackend  # needs `qmd pull` models: see LOCAL_HANDOFF

        return QmdBackend
    if system == "openviking":
        from teammembench.v2.adapters.openviking import OpenVikingBackend  # server in its own venv: .venv-openviking

        return OpenVikingBackend
    if system == "hindsight":
        from teammembench.v2.adapters.hindsight import HindsightBackend  # server in its own venv: .venv-hindsight

        return HindsightBackend
    if system == "loom":
        from teammembench.v2.adapters.loom import LoomBackend

        return LoomBackend
    if system == "kyb":
        from teammembench.v2.adapters.kyb import KybBackend

        return KybBackend
    raise KeyError(f"no v2 adapter for {system!r} yet")

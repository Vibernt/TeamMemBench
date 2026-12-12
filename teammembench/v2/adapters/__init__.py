"""v2 adapters: real, pinned packages implementing `teammembench.v2.backend.MemoryBackendV2`.

Each module starts with its departures block (`v2/ADAPTER_SPEC.md` §8). Packages are imported lazily so the harness
loads without them.
"""

from __future__ import annotations

from typing import Callable

from teammembench.v2.backend import MemoryBackendV2


def factory(system: str) -> Callable[[], MemoryBackendV2]:
    if system == "chroma":
        from teammembench.v2.adapters.chroma import ChromaBackend

        return ChromaBackend
    raise KeyError(f"no v2 adapter for {system!r} yet")

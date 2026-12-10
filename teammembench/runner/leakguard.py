"""Pre-session LeakGuard ensuring scorer-only files, answers, and future references stay invisible."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from ..verify.hashing import sha256_file


class LeakError(RuntimeError):
    """Raised when scorer-only secrets, answers, or benchmark paths leak into an agent view."""


class LeakGuard:
    """Scans prompt, sandbox env, and workspace files before each session starts."""

    def __init__(
        self,
        *,
        task_id: str,
        forbidden_strings: Iterable[str] = (),
        forbidden_hashes: Iterable[str] = (),
    ) -> None:
        self.task_id = task_id
        self.forbidden_strings = tuple(
            s for s in ("scorer_only", "planted_mistakes", "expect_failed", "TEAMMEMBENCH_SCORER", *forbidden_strings) if s
        )
        self.forbidden_hashes = set(forbidden_hashes)

    def check(
        self,
        *,
        prompt: str,
        env: dict[str, str],
        roots: Iterable[Path],
    ) -> None:
        hits: list[str] = []
        for label, text in [("prompt", prompt), *[(f"env:{k}", v) for k, v in sorted(env.items())]]:
            for pat in self.forbidden_strings:
                if pat in text:
                    hits.append(f"{label} contains forbidden token {pat!r}")

        for root in roots:
            root = Path(root)
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if ".git" in path.parts or "target" in path.parts or "node_modules" in path.parts or not path.is_file():
                    continue
                if self.forbidden_hashes and sha256_file(path) in self.forbidden_hashes:
                    hits.append(f"file {path.name} matches forbidden scorer/reference hash")
                text = path.read_text(encoding="utf-8", errors="ignore")
                for pat in self.forbidden_strings:
                    if pat in text:
                        hits.append(f"file {path.name} contains forbidden token {pat!r}")
                if len(hits) >= 10:
                    break
        if hits:
            raise LeakError("; ".join(hits[:10]))

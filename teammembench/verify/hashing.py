"""Deterministic canonical JSON & SHA-256 hashing utilities (stdlib only)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any
import json

DEFAULT_EXCLUDE_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "venv",
        "runs",
        "tmp",
        "node_modules",
        "target",
    }
)


def canonical_json_bytes(obj: Any) -> bytes:
    """Serialize any JSON-compatible object deterministically for cryptographic hashing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_json(obj: Any) -> str:
    """Return lowercase hex SHA-256 of canonically serialized JSON."""
    return sha256_bytes(canonical_json_bytes(obj))


def sha256_file(path: Path) -> str:
    """Stream-hash a file on disk without reading huge artifacts all at once."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def hash_directory_tree(
    root: Path,
    *,
    subdirs: tuple[str, ...] | None = None,
    exclude_dirs: frozenset[str] = DEFAULT_EXCLUDE_DIRS,
    exclude_files: frozenset[str] = frozenset({".DS_Store"}),
) -> dict[str, str]:
    """Return sorted `{posix_relpath: sha256}` across `root` (or selected `subdirs`)."""
    root = Path(root).resolve()
    targets = [root / s for s in subdirs] if subdirs is not None else [root]
    out: dict[str, str] = {}
    for target in targets:
        if not target.exists():
            continue
        if target.is_file():
            rel = target.relative_to(root).as_posix()
            out[rel] = sha256_file(target)
            continue
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = sorted(d for d in dirnames if d not in exclude_dirs)
            for fname in sorted(filenames):
                if fname in exclude_files:
                    continue
                fpath = Path(dirpath) / fname
                if fpath.is_file():
                    rel = fpath.relative_to(root).as_posix()
                    out[rel] = sha256_file(fpath)
    return dict(sorted(out.items()))


def tree_digest(file_hashes: dict[str, str]) -> str:
    """Compute a single deterministic SHA-256 digest over a `{path: sha256}` map."""
    return sha256_json(dict(sorted(file_hashes.items())))

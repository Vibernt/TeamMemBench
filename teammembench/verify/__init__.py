"""Cryptographic hashing, manifest building, and tamper-evident run verification."""

from __future__ import annotations

from .hashing import (
    canonical_json_bytes,
    hash_directory_tree,
    sha256_bytes,
    sha256_file,
    sha256_json,
    tree_digest,
)
from .manifest import (
    CORPUS_MANIFEST_SCHEMA,
    DEFAULT_JUDGE_CANDIDATE_MODELS,
    DEFAULT_JUDGE_VENDOR,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_RUNNER_MODEL,
    DEFAULT_RUNNER_VENDOR,
    RUN_MANIFEST_SCHEMA,
    build_corpus_manifest,
    build_run_manifest,
    check_corpus_manifest,
)
from .verifier import VerificationResult, verify_run_bundle

__all__ = [
    "CORPUS_MANIFEST_SCHEMA",
    "DEFAULT_JUDGE_CANDIDATE_MODELS",
    "DEFAULT_JUDGE_VENDOR",
    "DEFAULT_REASONING_EFFORT",
    "DEFAULT_RUNNER_MODEL",
    "DEFAULT_RUNNER_VENDOR",
    "RUN_MANIFEST_SCHEMA",
    "VerificationResult",
    "build_corpus_manifest",
    "build_run_manifest",
    "canonical_json_bytes",
    "check_corpus_manifest",
    "hash_directory_tree",
    "sha256_bytes",
    "sha256_file",
    "sha256_json",
    "tree_digest",
    "verify_run_bundle",
]

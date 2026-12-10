"""Parameterized 150-task corpus generator, 0.94+ cosine/scale distractors, and $0 self-check."""

from .distractors import (
    cosine_similarity,
    generate_background_corpus,
    verify_high_cosine_pairs,
)
from .generator import (
    build_corpus_tasks,
    parameterize_task,
    write_corpus,
)
from .self_check import run_self_check

__all__ = [
    "build_corpus_tasks",
    "cosine_similarity",
    "generate_background_corpus",
    "parameterize_task",
    "run_self_check",
    "verify_high_cosine_pairs",
    "write_corpus",
]

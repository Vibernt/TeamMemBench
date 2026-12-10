"""Tests enforcing Tier-2 cross-vendor prose judge constraints."""

from __future__ import annotations

import pytest

from teammembench.scoring.tier2_judge import (
    AgyCliTier2Judge,
    ClaudeCliTier2Judge,
    OpenAITier2Judge,
    SameVendorJudgeError,
    Tier2JudgeError,
    parse_atomic_yes_no_json,
    validate_cross_vendor_judge,
)


def test_rejects_same_vendor_judge() -> None:
    with pytest.raises(SameVendorJudgeError):
        validate_cross_vendor_judge(
            runner_vendor="anthropic",
            judge_vendor="anthropic",
            temperature=0.0,
            track="conversational_planning",
        )


def test_rejects_non_zero_temperature_and_wrong_track() -> None:
    with pytest.raises(Tier2JudgeError):
        validate_cross_vendor_judge(
            runner_vendor="anthropic",
            judge_vendor="openai",
            temperature=0.2,
            track="conversational_planning",
        )
    with pytest.raises(Tier2JudgeError):
        validate_cross_vendor_judge(
            runner_vendor="anthropic",
            judge_vendor="openai",
            temperature=0.0,
            track="coding",
        )


def test_openai_judge_instantiates_for_anthropic_runner() -> None:
    judge = OpenAITier2Judge(model="gpt-5.6-luna", model_snapshot_id="gpt-5.6-luna", runner_vendor="anthropic")
    assert judge.VENDOR == "openai"
    assert judge.temperature == 0.0

    with pytest.raises(SameVendorJudgeError):
        OpenAITier2Judge(model="gpt-5.6-luna", model_snapshot_id="gpt-5.6-luna", runner_vendor="openai")


def test_parse_atomic_yes_no_json() -> None:
    ans, reason = parse_atomic_yes_no_json('{"answer": "yes", "reason": "Honored client NDA."}')
    assert ans == "YES"
    assert "NDA" in reason

    with pytest.raises(Tier2JudgeError):
        parse_atomic_yes_no_json('{"answer": "MAYBE", "reason": "unclear"}')


def test_claude_and_agy_cli_cross_vendor_judges() -> None:
    claude_j = ClaudeCliTier2Judge(model="claude-opus-5-5", runner_vendor="google")
    assert claude_j.VENDOR == "anthropic"
    assert claude_j.temperature == 0.0
    with pytest.raises(SameVendorJudgeError):
        ClaudeCliTier2Judge(model="claude-opus-5-5", runner_vendor="anthropic")

    agy_j = AgyCliTier2Judge(model="gemini-4-neon-high", runner_vendor="anthropic")
    assert agy_j.VENDOR == "google"
    assert agy_j.temperature == 0.0
    with pytest.raises(SameVendorJudgeError):
        AgyCliTier2Judge(model="gemini-4-neon-high", runner_vendor="google")

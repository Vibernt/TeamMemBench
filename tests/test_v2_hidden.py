"""The hidden set round-trips through encryption, and the manifest catches any change."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from teammembench.v2 import hidden

ROOT = Path(__file__).resolve().parents[1]


def test_roundtrip_and_tamper(tmp_path, monkeypatch):
    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    plain = tmp_path / "plain"
    plain.mkdir()
    src = json.loads((ROOT / "v2" / "templates" / "coding.json").read_text())[:2]
    (plain / "x.json").write_text(json.dumps(src))
    arc, man = tmp_path / "h.enc", tmp_path / "MANIFEST.json"
    monkeypatch.setenv("TMB_HIDDEN_PASSPHRASE", "correct horse battery staple")
    m = hidden.encrypt(plain, arc, man)
    assert b"template_id" not in arc.read_bytes() and len(m["templates"]) == 2
    out = tmp_path / "out"
    got = hidden.decrypt(out, arc, man)
    assert got["files"] == m["files"]
    (out / "x.json").write_text(json.dumps(src[:1]))
    with pytest.raises(SystemExit):
        hidden.verify(out, man)
    monkeypatch.setenv("TMB_HIDDEN_PASSPHRASE", "wrong passphrase, long enough")
    with pytest.raises(SystemExit):
        hidden.decrypt(tmp_path / "out2", arc, man)

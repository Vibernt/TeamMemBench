"""The agent's run_command cannot see other runs, the benchmark checkout or the machine's home folders."""

from __future__ import annotations

from pathlib import Path

import pytest

from teammembench.v2 import sandbox


def test_sandbox_probes():
    mode = sandbox.detect()
    if mode == "none":
        pytest.skip("no sandbox on this machine (install bubblewrap on Linux)")
    r = sandbox.check(mode)
    assert r["ok"], r


def test_wrap_none_is_plain_shell(tmp_path):
    argv = sandbox.wrap("echo hi", mode="none", rw=[tmp_path], env={}, cwd=tmp_path)
    assert argv[:2] == ["/bin/sh", "-c"]


def test_bwrap_argv_binds_only_what_it_is_given(tmp_path):
    ws, home, other = tmp_path / "ws", tmp_path / "home", tmp_path / "other"
    for d in (ws, home, other):
        d.mkdir()
    argv = sandbox.wrap("true", mode="bwrap", rw=[ws, home], env={"PATH": "/usr/bin"}, cwd=ws)
    binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
    assert binds == [str(ws.resolve()), str(home.resolve())]
    assert str(other) not in " ".join(argv) and "--unshare-all" in argv


def test_sandbox_exec_profile_denies_users_and_temp(tmp_path):
    argv = sandbox.wrap("true", mode="sandbox-exec", rw=[tmp_path], env={"PATH": "/usr/bin"}, cwd=tmp_path)
    profile = argv[2]
    assert '(subpath "/Users")' in profile and "(deny network*)" in profile
    assert "(deny file-read-data" in profile
    # the allow for the workspace comes after the deny rule
    assert profile.rfind(str(tmp_path.resolve())) > profile.find("(deny file-read-data")
    # interpreter directories (including unresolved venv/uv symlink paths) are allowed read-only
    import sys

    assert str(Path(sys.executable).resolve().parent) in profile
    assert str(Path(sys.executable).parent) in profile


def test_runner_tool_cannot_read_a_sibling_run(tmp_path):
    mode = sandbox.detect()
    if mode == "none":
        pytest.skip("no sandbox on this machine")
    import threading

    from teammembench.v2.runner import ToolBox
    from teammembench.v2.templates import instantiate, load_templates

    t = load_templates(Path(__file__).resolve().parents[1] / "v2" / "templates")[0]
    task = instantiate(t, seed=1, setup="S1", variant="structured")
    sib = tmp_path / "other-run"
    sib.mkdir()
    (sib / "answer.md").write_text("the answer")
    ws, home = tmp_path / "ws", tmp_path / "home"
    ws.mkdir()
    home.mkdir()
    box = ToolBox(task, task["agents"][0]["person"], arm="no_memory", repo=ws, backend=None, docs=None,
                  docs_lock=threading.Lock(), leases=None, home=home, sandbox=mode)
    out = box.call("run_command", {"command": f"cat {sib / 'answer.md'}; grep -r 'the answer' {tmp_path} | head"})
    assert "the answer" not in out

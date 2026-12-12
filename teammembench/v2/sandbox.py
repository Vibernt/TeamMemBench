"""Sandbox for the agent's `run_command` tool: the agent's shell sees only its own clone, the shared origin and its
own home folder, never other runs, snapshots, results, templates or the benchmark checkout.

Found in the first real-model smoke run: without a sandbox an agent ran a filesystem search, found other runs'
copies of the same task files under the temp folder, and read them. On a machine running many runs in parallel that
leaks answers between runs (contamination) and lets an agent read the templates. The file tools were already confined
to the clone; this closes the shell.

Modes (`TMB_SANDBOX` or the matrix's `--sandbox`; default `auto`):

    bwrap         Linux, bubblewrap (`apt install bubblewrap`). A new mount namespace with the system folders read-only,
                  the toolchain folders on PATH read-only, the clone / origin / home read-write, an empty /tmp, no
                  network and its own PID namespace. Nothing else exists inside.
    sandbox-exec  macOS, the built-in Seatbelt. Denies reading and writing under /Users, /Volumes, the temp folders
                  and the matrix output, except the clone, origin, home and the toolchain folders; denies network.
    none          No sandbox. Allowed only for tests and with `--allow-unsandboxed`; recorded in every run bundle.

`python -m teammembench.v2 sandbox-check` runs probes (read outside must fail, write inside must work, python, git
and pytest must run) and prints the verdict; run it once on a new machine before the matrix.
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

SYSTEM_RO = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/opt", "/nix", "/run/current-system")


def detect() -> str:
    want = os.environ.get("TMB_SANDBOX", "auto")
    if want != "auto":
        return want
    if platform.system() == "Linux" and shutil.which("bwrap") and _bwrap_works():
        return "bwrap"
    if platform.system() == "Darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    return "none"


_BWRAP_OK: bool | None = None


def _bwrap_works() -> bool:
    global _BWRAP_OK
    if _BWRAP_OK is None:
        try:
            r = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "--die-with-parent", "true"],
                               capture_output=True, timeout=10)
            _BWRAP_OK = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            _BWRAP_OK = False
    return _BWRAP_OK


def _toolchain_dirs(path_env: str) -> list[Path]:
    """Folders the agent's commands need to read: the interpreter's prefix and every folder on PATH."""
    out = {Path(sys.base_prefix), Path(sys.prefix)}
    for d in path_env.split(os.pathsep):
        if d and Path(d).is_dir():
            out.add(Path(d))
    return sorted(p.resolve() for p in out)


def wrap(command: str, *, mode: str, rw: list[Path], env: dict[str, str], cwd: Path) -> list[str]:
    """The argv that runs `command` (a shell string) in the sandbox."""
    rw = [Path(p).resolve() for p in rw]
    if mode == "none":
        return ["/bin/sh", "-c", command]
    if mode == "bwrap":
        args = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all", "--proc", "/proc", "--dev", "/dev",
                "--tmpfs", "/tmp"]
        for d in SYSTEM_RO:
            p = Path(d)
            if p.is_symlink():
                args += ["--symlink", os.readlink(p), d]
            elif p.exists():
                args += ["--ro-bind", d, d]
        for d in _toolchain_dirs(env.get("PATH", "")):
            if not any(str(d).startswith(s + "/") or str(d) == s for s in SYSTEM_RO):
                args += ["--ro-bind-try", str(d), str(d)]
        for d in rw:
            args += ["--bind", str(d), str(d)]
        args += ["--chdir", str(Path(cwd).resolve()), "/bin/sh", "-c", command]
        return args
    if mode == "sandbox-exec":
        def q(p: Path) -> str:
            return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'

        deny = [Path("/Users"), Path("/Volumes"), Path("/private/tmp"), Path("/private/var/folders"),
                Path(tempfile.gettempdir()).resolve()]
        # Include both resolved and unresolved interpreter/venv prefixes so macOS symlinked toolchains (e.g. uv) work.
        allow_ro_set = set(_toolchain_dirs(env.get("PATH", "")))
        for raw_p in (Path(sys.executable), Path(sys.prefix), Path(sys.base_prefix)):
            if raw_p.exists():
                allow_ro_set.add(raw_p.parent if raw_p.is_file() else raw_p)
                allow_ro_set.add(raw_p.resolve().parent if raw_p.is_file() else raw_p.resolve())
                if raw_p.is_file():
                    allow_ro_set.add(raw_p.parent.parent)
                    allow_ro_set.add(raw_p.resolve().parent.parent)
        allow_ro = sorted(allow_ro_set)
        # Deny `file-read-data` (blocks reading files AND listing directories, including `find`/`ls`) and `file-write*`
        # while allowing `file-read-metadata` (lstat/readlink traversal needed by macOS dyld, git, and venv symlinks).
        profile = ["(version 1)", "(allow default)", "(deny network*)",
                   "(allow network* (remote unix-socket))",
                   "(deny file-read-data file-write* " + " ".join(f"(subpath {q(d)})" for d in deny) + ")",
                   "(allow file-read-data " + " ".join(f"(subpath {q(d)})" for d in allow_ro) + ")",
                   "(allow file-read-data file-write* " + " ".join(f"(subpath {q(d)})" for d in rw) + ")"]
        return ["sandbox-exec", "-p", "\n".join(profile), "/bin/sh", "-c", command]
    raise ValueError(f"unknown sandbox mode {mode!r}")


def run(command: str, *, mode: str, rw: list[Path], env: dict[str, str], cwd: Path,
        timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(wrap(command, mode=mode, rw=rw, env=env, cwd=cwd), cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=timeout)


def check(mode: str | None = None) -> dict[str, object]:
    """Probe the sandbox: what an agent's command can and cannot see."""
    mode = mode or detect()
    res: dict[str, object] = {"mode": mode}
    with tempfile.TemporaryDirectory(prefix="tmb-sbx-") as td:
        root = Path(td)
        inside, home, outside = root / "ws", root / "home", root / "other-run"
        for d in (inside, home, outside):
            d.mkdir()
        (outside / "secret.txt").write_text("leak")
        env = {k: os.environ[k] for k in ("PATH", "LANG") if k in os.environ}
        env.update(HOME=str(home), TMPDIR=str(home / "tmp"))
        (home / "tmp").mkdir()

        def go(cmd: str) -> subprocess.CompletedProcess[str]:
            return run(cmd, mode=mode, rw=[inside, home], env=env, cwd=inside, timeout=60)

        res["read_outside_blocked"] = go(f"cat {outside / 'secret.txt'}").returncode != 0
        res["find_outside_blocked"] = "secret.txt" not in go(f"find {root} -name secret.txt 2>/dev/null").stdout
        bench = Path(__file__).resolve().parents[2] / "v2" / "templates"
        res["benchmark_templates_blocked"] = go(f"ls {bench} 2>/dev/null | head -1").stdout.strip() == ""
        res["write_inside_ok"] = go("echo x > f.txt && cat f.txt").stdout.strip() == "x"
        res["python_ok"] = go(f"{sys.executable} -c 'print(1+1)'").stdout.strip() == "2"
        res["git_ok"] = go("git init -q . && git status --short >/dev/null && echo ok").stdout.strip() == "ok"
        res["pytest_ok"] = go(f"{sys.executable} -m pytest --version").returncode == 0
        res["network_blocked"] = go(f"{sys.executable} -c \"import socket;socket.create_connection(('1.1.1.1',53),3)\"").returncode != 0
    must = ["read_outside_blocked", "find_outside_blocked", "benchmark_templates_blocked", "write_inside_ok",
            "python_ok", "git_ok"]
    res["ok"] = mode != "none" and all(res[k] for k in must)
    return res

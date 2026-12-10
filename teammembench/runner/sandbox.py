"""Portable isolated workspace, side-channel closure, and network-policy guard."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterable

BLOCKED_INSTRUCTION_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "AGENTS.override.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "GEMINI.md",
    ".cursorrules",
    ".windsurfrules",
    ".clinerules",
    "copilot-instructions.md",
)

BLOCKED_AGENT_DIRS: tuple[str, ...] = (
    ".agents",
    ".codex",
    ".claude",
    ".cursor",
    ".gemini",
    ".windsurf",
    ".lattice",
)

ANCESTOR_BLOCKED_NAMES: tuple[str, ...] = BLOCKED_INSTRUCTION_FILES + BLOCKED_AGENT_DIRS

CLAUDE_AUTH_JSON_WHITELIST_KEYS: tuple[str, ...] = (
    "oauthAccount",
    "userID",
    "hasCompletedOnboarding",
    "firstStartTime",
    "installMethod",
    "autoUpdates",
)

STRIPPED_ENV_KEYS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "MEM0_API_KEY",
    "SUPERMEMORY_API_KEY",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
)


class SideChannelError(RuntimeError):
    """Raised when an auto-loaded instruction file or hidden agent folder appears in workspace or home."""


@dataclass(frozen=True)
class NetworkPolicy:
    """Network isolation policy applied to agent execution sandboxes."""

    isolation_mode: str = "local_process"  # "local_process" | "docker_isolated"
    allowed_hosts: tuple[str, ...] = ()
    docker_image: str = "python:3.12-slim"

    def wrap_command(self, cmd: list[str], *, cwd: Path, env: dict[str, str]) -> list[str]:
        if self.isolation_mode == "docker_isolated":
            # In docker_isolated mode, disallow outbound traffic unless explicitly whitelisted at host/bridge
            args = [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "-v",
                f"{cwd}:{cwd}",
                "-w",
                str(cwd),
            ]
            for k, v in sorted(env.items()):
                args += ["-e", f"{k}={v}"]
            args.append(self.docker_image)
            args.extend(cmd)
            return args
        return cmd


def _is_blocked_rel(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    if not parts:
        return False
    if parts[-1] in BLOCKED_INSTRUCTION_FILES:
        return True
    if any(part in BLOCKED_AGENT_DIRS for part in parts):
        return True
    if rel_path.replace("\\", "/").endswith(".github/copilot-instructions.md"):
        return True
    return False


def scan_blocked_channels(root: Path) -> list[str]:
    """Return sorted relative paths of any blocked instruction files or agent directories under `root`."""
    root = Path(root)
    hits: list[str] = []
    if not root.exists():
        return hits
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = [d for d in sorted(dirnames) if d != ".git"]
        for d in list(dirnames):
            if d in BLOCKED_AGENT_DIRS:
                hits.append((rel_dir / d).as_posix())
                dirnames.remove(d)
        for fname in sorted(filenames):
            rel = (rel_dir / fname).as_posix()
            if _is_blocked_rel(rel):
                hits.append(rel)
    return sorted(hits)


def scan_git_history_channels(clone_dir: Path) -> list[str]:
    """Return any blocked instruction paths ever committed on any git ref of `clone_dir`."""
    if not (clone_dir / ".git").exists():
        return []
    proc = subprocess.run(
        ["git", "log", "--all", "--name-only", "--format="],
        cwd=clone_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    return sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.strip() and _is_blocked_rel(ln.strip())})


def scan_ancestor_contamination(path: Path) -> list[str]:
    """Walk every ancestor directory of `path` up to `/` checking for stray agent instruction files or config dirs."""
    resolved = Path(path).resolve()
    hits: list[str] = []
    # Check ancestors strictly above `resolved` (and `resolved.parent` up to filesystem root)
    for anc in resolved.parents:
        for name in ANCESTOR_BLOCKED_NAMES:
            cand = anc / name
            if cand.exists() or cand.is_symlink():
                hits.append(str(cand))
    return sorted(set(hits))


def assert_workspace_clean(clone_dir: Path, home_dir: Path | None = None, *, check_ancestors: bool = False) -> None:
    """Raise `SideChannelError` if any auto-loaded agent instruction channel exists."""
    problems: list[str] = []
    tree_hits = scan_blocked_channels(clone_dir)
    if tree_hits:
        problems.append(f"blocked instruction channels in workspace: {tree_hits}")
    hist_hits = scan_git_history_channels(clone_dir)
    if hist_hits:
        problems.append(f"blocked instruction channels in git history: {hist_hits}")
    if home_dir is not None:
        home_hits = scan_blocked_channels(home_dir)
        if home_hits:
            problems.append(f"blocked instruction channels in persona home: {home_hits}")
    if check_ancestors:
        anc_hits = scan_ancestor_contamination(clone_dir)
        if anc_hits:
            problems.append(f"blocked instruction channels in ancestor directories: {anc_hits}")
    if problems:
        raise SideChannelError("; ".join(problems))


def strip_instruction_channels(root: Path) -> list[str]:
    """Remove any auto-loaded instruction files/dirs before seeding a sandbox."""
    removed: list[str] = []
    for rel in scan_blocked_channels(root):
        target = Path(root) / rel
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            removed.append(rel)
        elif target.exists():
            target.unlink(missing_ok=True)
            removed.append(rel)
    return removed


def build_isolated_env(home_dir: Path, persona: str) -> dict[str, str]:
    """Build a minimal subprocess environment stripped of host secrets and API keys."""
    xdg_cfg = home_dir / ".config"
    xdg_cache = home_dir / ".cache"
    xdg_data = home_dir / ".local" / "share"
    env = {
        "HOME": str(home_dir),
        "XDG_CONFIG_HOME": str(xdg_cfg),
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_DATA_HOME": str(xdg_data),
        "USER": f"tmb-{persona}",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "TZ": "UTC",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "TEAMMEMBENCH_ACTOR": persona,
    }
    for k in STRIPPED_ENV_KEYS:
        env.pop(k, None)
    return env


def prepare_isolated_cli_home(
    harness_id: str,
    persona: str,
    *,
    auth_mode: str = "api_key",
    real_home: Path | None = None,
    mcp_url: str | None = None,
    tmp_parent: Path | None = None,
) -> tuple[Path, dict[str, str], dict[str, Any]]:
    """Create a fresh `0o700` auth-only isolated HOME directory for a CLI harness session.

    NEVER mounts or points to the user's real `$HOME` directly. Copies/symlinks ONLY minimal
    whitelisted auth credentials (zero `CLAUDE.md`, `AGENTS.md`, `config.toml`, `memories/`,
    `skills/`, or host MCP server definitions).
    """
    parent_dir = str(tmp_parent) if tmp_parent is not None else ("/tmp" if Path("/tmp").is_dir() else None)
    iso_home = Path(tempfile.mkdtemp(prefix=f"tmb-cli-{harness_id}-{persona}-", dir=parent_dir)).resolve()
    os.chmod(iso_home, 0o700)

    for sub in (".config", ".cache", ".local/share"):
        d = iso_home / sub
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)

    src_home = Path(real_home).resolve() if real_home is not None else Path.home().resolve()
    env = build_isolated_env(iso_home, persona)
    if auth_mode == "oauth_local" and os.environ.get("USER"):
        # Preserve OS login username so macOS Keychain credential lookup succeeds inside isolated HOME
        env["USER"] = os.environ["USER"]
    whitelisted_auth: list[str] = []
    active_mcps: list[str] = ["teammem"] if mcp_url else []

    def _link_macos_keychains() -> None:
        if sys.platform != "darwin":
            return
        kc_src = src_home / "Library" / "Keychains"
        if kc_src.exists():
            lib_dir = iso_home / "Library"
            lib_dir.mkdir(parents=True, exist_ok=True)
            kc_dst = lib_dir / "Keychains"
            if not kc_dst.exists() and not kc_dst.is_symlink():
                os.symlink(kc_src, kc_dst)
            whitelisted_auth.append("Library/Keychains (symlink)")

    if harness_id == "claude_code":
        claude_dir = iso_home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(claude_dir, 0o700)
        # Do NOT set CLAUDE_CONFIG_DIR on macOS so Keychain lookup keeps default service key.
        env.pop("CLAUDE_CONFIG_DIR", None)
        if auth_mode == "oauth_local":
            _link_macos_keychains()
            src_cfg = src_home / ".claude.json"
            if src_cfg.is_file():
                try:
                    raw_cfg = json.loads(src_cfg.read_text(encoding="utf-8"))
                    sanitized = {k: raw_cfg[k] for k in CLAUDE_AUTH_JSON_WHITELIST_KEYS if k in raw_cfg}
                except ValueError:
                    sanitized = {}
                dst_cfg = iso_home / ".claude.json"
                dst_cfg.write_text(json.dumps(sanitized, indent=2) + "\n", encoding="utf-8")
                os.chmod(dst_cfg, 0o600)
                whitelisted_auth.append(".claude.json (auth keys only)")
            src_creds = src_home / ".claude" / ".credentials.json"
            if src_creds.is_file():
                dst_creds = claude_dir / ".credentials.json"
                shutil.copy2(src_creds, dst_creds)
                os.chmod(dst_creds, 0o600)
                whitelisted_auth.append(".claude/.credentials.json")

    elif harness_id == "codex_cli":
        codex_dir = iso_home / ".codex"
        codex_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(codex_dir, 0o700)
        env["CODEX_HOME"] = str(codex_dir)
        if auth_mode == "oauth_local":
            src_auth = src_home / ".codex" / "auth.json"
            if src_auth.is_file():
                dst_auth = codex_dir / "auth.json"
                shutil.copy2(src_auth, dst_auth)
                os.chmod(dst_auth, 0o600)
                whitelisted_auth.append(".codex/auth.json")

    elif harness_id == "antigravity":
        if auth_mode == "oauth_local":
            _link_macos_keychains()
        gem_cfg = iso_home / ".gemini" / "config"
        gem_cfg.mkdir(parents=True, exist_ok=True)
        os.chmod(iso_home / ".gemini", 0o700)
        os.chmod(gem_cfg, 0o700)
        mcp_payload: dict[str, Any] = {"mcpServers": {}}
        if mcp_url:
            mcp_payload["mcpServers"]["teammem"] = {"disabled": False, "serverUrl": mcp_url}
        mcp_file = gem_cfg / "mcp_config.json"
        mcp_file.write_text(json.dumps(mcp_payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(mcp_file, 0o600)

    elif harness_id == "hermes":
        hermes_dir = iso_home / ".hermes"
        hermes_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(hermes_dir, 0o700)
        env["HERMES_HOME"] = str(hermes_dir)

    audit = {
        "isolated_home": True,
        "isolated_home_path": str(iso_home),
        "auth_mode": auth_mode,
        "auth_only_whitelist": whitelisted_auth,
        "user_harness_memory_disabled": True,
        "active_mcp_servers": active_mcps,
    }
    return iso_home, env, audit


def _git(cwd: Path, *args: str, author: tuple[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    name, email = author or ("tmb-harness", "harness@teammembench.invalid")
    env.update(
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME="tmb-harness",
        GIT_COMMITTER_EMAIL="harness@teammembench.invalid",
        GIT_TERMINAL_PROMPT="0",
    )
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
    return proc


class RunWorkspace:
    """Isolated git-backed multi-persona sandbox for a single benchmark task run."""

    def __init__(self, base_dir: Path, source_dir: Path | None, personas: Iterable[str]) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.source_dir = Path(source_dir).resolve() if source_dir is not None else None
        self.personas = tuple(personas)
        self.origin_git = self.base_dir / "origin.git"
        self.controller_repo = self.base_dir / "controller_repo"

    def clone_dir(self, persona: str) -> Path:
        return self.base_dir / "clones" / persona

    def home_dir(self, persona: str) -> Path:
        return self.base_dir / "homes" / persona

    def initialize(self) -> None:
        if self.base_dir.exists():
            shutil.rmtree(self.base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        seed_dir = self.base_dir / "_seed"
        if self.source_dir is not None and self.source_dir.exists():
            shutil.copytree(
                self.source_dir,
                seed_dir,
                ignore=shutil.ignore_patterns(".git", "target", "node_modules", "__pycache__", ".venv"),
            )
            strip_instruction_channels(seed_dir)
        else:
            seed_dir.mkdir(parents=True, exist_ok=True)
            (seed_dir / "README.md").write_text("# Workspace\n", encoding="utf-8")

        _git(seed_dir, "init", "-q", "-b", "main")
        _git(seed_dir, "add", "-A")
        _git(seed_dir, "commit", "-qm", "initial template")
        _git(self.base_dir, "clone", "-q", "--bare", str(seed_dir), str(self.origin_git))
        shutil.rmtree(seed_dir)

        for path in [self.controller_repo] + [self.clone_dir(p) for p in self.personas]:
            path.parent.mkdir(parents=True, exist_ok=True)
            _git(self.base_dir, "clone", "-q", str(self.origin_git), str(path))
            exclude = path / ".git" / "info" / "exclude"
            with exclude.open("a", encoding="utf-8") as fh:
                fh.write("PR_DESCRIPTION.md\n.tmb_session_output.json\n")

        for p in self.personas:
            h = self.home_dir(p)
            h.mkdir(parents=True, exist_ok=True)
            os.chmod(h, 0o700)

    def pull(self, clone: Path) -> bool:
        proc = _git(clone, "pull", "-q", "--rebase", "origin", "main", check=False)
        return proc.returncode == 0

    def commit_push(self, clone: Path, persona: str, message: str) -> tuple[bool, str]:
        _git(clone, "add", "-A")
        _git(clone, "commit", "-q", "--allow-empty", "-m", message, author=(persona, f"{persona}@teammembench.invalid"))
        push = _git(clone, "push", "-q", "origin", "HEAD:main", check=False)
        if push.returncode == 0:
            return True, ""
        # Attempt one clean rebase in concurrent multi-agent runs; report true git conflict if non-fast-forward fails
        reb = _git(clone, "pull", "-q", "--rebase", "origin", "main", check=False)
        if reb.returncode != 0:
            _git(clone, "rebase", "--abort", check=False)
            return False, f"git rebase conflict during concurrent push: {reb.stderr.strip()}"
        push2 = _git(clone, "push", "-q", "origin", "HEAD:main", check=False)
        if push2.returncode != 0:
            return False, f"git push rejected after rebase: {push2.stderr.strip()}"
        return True, ""

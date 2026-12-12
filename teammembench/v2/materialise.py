"""Build a v2 task's starting state on disk: the team repo (with real authored, dated commits) and the docs workspace.

Artefact events land as follows (all setups unless noted):
- `file`, `commit`, template `repo.files` / `repo.commits`: git commits by that person at that time
- `pr_comment`: appended to `reviews/PR-<pr>.md` and committed by the commenter
- `ticket`: written to its `ref` path (default `tickets/<id>.md`) and committed
- `doc_edit`: a revision in the docs workspace (S3); in S1 and S2 the file `docs/<doc_id>.md`
- `docs` seed: the docs workspace (S3); in S1 and S2 each document's last revision becomes `docs/<doc_id>.md`
- `doc_comment`: a thread in the docs workspace (S3 only)

Memory and conversation events are not written here: the harness ingests them into memory systems.

v2 differs from v1's sandbox on purpose: committed AGENTS.md / CLAUDE.md files are allowed inside the task repo,
because in S1 they are how teams share knowledge. The host's own home directory stays guarded by the runner.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from teammembench.docsws.core import Workspace

REPO_ROOT = Path(__file__).resolve().parents[2]
SANDBOXES = REPO_ROOT / "sandboxes"
HARNESS_AUTHOR = ("TeamMemBench Harness", "harness@teammembench.invalid")


@dataclass
class Materialised:
    repo: Path
    docs: Workspace | None
    commits: list[dict[str, Any]]


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    full = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, **(env or {})}
    out = subprocess.run(["git", *args], cwd=repo, env=full, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _person_env(name: str, email: str, at: str) -> dict[str, str]:
    stamp = at.replace("Z", ":00+0000") if at.endswith("Z") and at.count(":") == 1 else at
    return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}


def _write(repo: Path, rel: str, content: str, *, append: bool = False) -> None:
    path = (repo / rel).resolve()
    if repo.resolve() not in path.parents:
        raise ValueError(f"path escapes repo: {rel}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if append and path.exists():
        content = path.read_text(encoding="utf-8") + content
    path.write_text(content, encoding="utf-8")


def _commit(repo: Path, message: str, who: tuple[str, str], at: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message, env=_person_env(who[0], who[1], at))
    return _git(repo, "rev-parse", "HEAD")


def build(task: dict[str, Any], dest: str | Path, *, artefacts: bool = True) -> Materialised:
    """Create the task repo at `dest` (must not exist) and the docs workspace for S3.

    artefacts=False (the `no_memory` arm): only the sandbox and project setup; no teammate commits, files, PR
    comments, tickets or docs.
    """
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(dest)
    people = {p["id"]: (p["name"], f"{p['id']}@team.example") for p in task["people"]}
    repo_spec = task.get("repo") or {}
    sandbox = repo_spec.get("sandbox")
    if sandbox:
        shutil.copytree(SANDBOXES / sandbox, dest)
    else:
        dest.mkdir(parents=True)
    _git(dest, "init", "-q", "-b", "main")

    times = [x["at"] for x in task["timeline"]] + [c["at"] for c in repo_spec.get("commits", [])]
    docs_seed = task.get("docs_seed")
    if docs_seed and docs_seed.get("clock"):
        times.append(docs_seed["clock"])
    start = min(times) if times else task["agents"][0]["at"]
    commits: list[dict[str, Any]] = []
    sha = _commit(dest, "Baseline", HARNESS_AUTHOR, start)
    commits.append({"sha": sha, "author": "harness", "at": start, "message": "Baseline"})

    if repo_spec.get("files"):
        for rel, content in repo_spec["files"].items():
            _write(dest, rel, content)
        sha = _commit(dest, "Project setup", HARNESS_AUTHOR, start)
        commits.append({"sha": sha, "author": "harness", "at": start, "message": "Project setup"})

    if not artefacts:
        return Materialised(repo=dest, docs=None, commits=commits)

    s3 = task["setup"] == "S3"
    if docs_seed and not s3:
        for d in docs_seed["documents"]:
            last = d["revisions"][-1]
            _write(dest, f"docs/{d['doc_id']}.md", last["content"])
            who = people[last["author"]]
            sha = _commit(dest, f"Update {d['title']}", who, last["at"])
            commits.append({"sha": sha, "author": last["author"], "at": last["at"], "message": f"Update {d['title']}"})

    events = [dict(x, _kind="timeline") for x in task["timeline"]]
    events += [dict(c, type="commit", by=c["author"], _kind="repo") for c in repo_spec.get("commits", [])]
    events.sort(key=lambda x: x["at"])

    ws = Workspace.from_seed(docs_seed) if (s3 and docs_seed) else (Workspace(clock=start) if s3 else None)
    for ev in events:
        et = ev["type"]
        if et in ("memory", "conversation", "change"):
            continue
        who_id = ev.get("by")
        who = people.get(who_id, HARNESS_AUTHOR)
        at = ev["at"]
        if et == "file":
            _write(dest, ev["path"], ev["content"])
            msg = ev.get("message") or f"Add {ev['path']}"
        elif et == "commit":
            for rel, content in (ev.get("files") or {}).items():
                _write(dest, rel, content)
            msg = ev["message"]
        elif et == "pr_comment":
            name = people.get(who_id, HARNESS_AUTHOR)[0]
            _write(dest, f"reviews/PR-{ev['pr']}.md", f"\n### {name} ({at})\n\n{ev['body']}\n", append=True)
            msg = f"Review comment on PR #{ev['pr']}"
        elif et == "ticket":
            rel = ev.get("ref") or f"tickets/{ev.get('id') or 'ticket'}.md"
            _write(dest, rel, ev["body"] + "\n")
            msg = f"Ticket {rel}"
        elif et == "doc_edit":
            if s3:
                ws.set_clock(max(at, ws.clock))
                head = ws.read(who_id, ev["doc_id"])["rev"]
                ws.edit(who_id, ev["doc_id"], head, content=ev["content"], summary=ev.get("summary", ""))
                continue
            _write(dest, f"docs/{ev['doc_id']}.md", ev["content"])
            msg = ev.get("summary") or f"Edit docs/{ev['doc_id']}.md"
        elif et == "doc_comment":
            if s3:
                ws.set_clock(max(at, ws.clock))
                ws.comment(who_id, ev["doc_id"], ev["body"], anchor=ev.get("anchor", ""))
            continue
        else:
            raise ValueError(f"unknown event type {et}")
        sha = _commit(dest, msg, who, at)
        commits.append({"sha": sha, "author": who_id, "at": at, "message": msg, "event": ev.get("id")})

    if ws is not None:
        ws.set_clock(max(ws.clock, min(a["at"] for a in task["agents"])))
    return Materialised(repo=dest, docs=ws, commits=commits)


def clone_for(base: Path, dest: str | Path) -> Path:
    """Per-person checkout (S1, and both agents in coordination tasks). The base acts as the shared origin."""
    dest = Path(dest)
    subprocess.run(["git", "clone", "-q", str(base), str(dest)], check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})
    return dest

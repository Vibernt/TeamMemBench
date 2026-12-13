"""v2 agent runner: native-API agent loop, identical tools per setup, one run bundle per task run.

run_task:  materialise → bare origin + one checkout per agent person → place memory (same placement for every
           system) → agent session(s) (two concurrent sessions for coordination tasks) → probes and store export →
           grade → bundle.

Arms: `memory` (a MemoryBackendV2), `oracle`, `shared_artifacts_only` (repo + docs, no memory), `no_memory` (repo
tools on the starting repo without teammates' artefacts; no memory, no docs). `lock_control=True` adds lease tools.

End state graded: a single agent's own checkout (its working tree; pushing is not required). Coordination tasks:
the shared origin after both sessions (work not pushed is lost, as it would be for a real team) plus the docs.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Callable

from teammembench.docsws.tools import DOCS_TOOL_NAMES, dispatch as docs_dispatch
from teammembench.v2.arms import ActionLedger, LeaseRegistry, OracleBackend, place_task, store_key
from teammembench.v2.backend import MemoryBackendV2, UnsupportedOperation
from teammembench.v2.contract import RECALL_LIMIT_DEFAULT, agent_tools
from teammembench.v2.grader import EndState, grade
from teammembench.v2.materialise import build
from teammembench.v2.providers import Provider, ProviderError
from teammembench.v2 import sandbox as sbx

OUTPUT_LIMIT = 8000
COMMAND_TIMEOUT_S = 60
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ")


def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class ToolBox:
    """Executes one agent person's tool calls and logs every call."""

    def __init__(self, task: dict[str, Any], person: str, *, arm: str, repo: Path, backend: MemoryBackendV2 | None,
                 docs: Any | None, docs_lock: threading.Lock, leases: LeaseRegistry | None, home: Path,
                 sandbox: str = "none", shared_rw: list[Path] | None = None,
                 ledger: ActionLedger | None = None) -> None:
        self.task, self.person, self.arm, self.repo = task, person, arm, repo.resolve()
        self.sandbox = sandbox
        self.rw = [self.repo, Path(home), *(shared_rw or [])]  # what run_command may see: own clone, home, origin
        self.backend, self.docs, self.docs_lock, self.leases, self.home = backend, docs, docs_lock, leases, home
        self.ledger = ledger
        tool_arm = "memory" if arm in ("memory", "oracle") else arm
        self.tools = agent_tools(task["setup"], arm=tool_arm, has_repo=True, lock_control=leases is not None,
                                 external_ledger=ledger is not None)
        self.names = {t["name"] for t in self.tools}
        self.log: list[dict[str, Any]] = []
        self.store = store_key(task, person)

    def _path(self, rel: str) -> Path:
        p = (self.repo / rel).resolve()
        if p != self.repo and self.repo not in p.parents:
            raise PermissionError(f"path outside the repository: {rel}")
        if ".git" in p.relative_to(self.repo).parts:
            raise PermissionError("the .git directory is managed through git commands")
        return p

    def call(self, name: str, args: dict[str, Any]) -> str:
        t0 = time.monotonic()
        try:
            if name not in self.names:
                result: Any = {"ok": False, "error": f"no tool named {name!r}"}
            else:
                result = self._dispatch(name, args or {})
        except Exception as exc:  # errors go back to the agent, as a real tool would report them
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        if len(text) > OUTPUT_LIMIT:
            text = text[:OUTPUT_LIMIT] + f"\n[truncated {len(text) - OUTPUT_LIMIT} characters]"
        self.log.append({"tool": name, "args": args, "result": text[:2000], "ms": round((time.monotonic() - t0) * 1000, 1)})
        return text

    def _dispatch(self, name: str, a: dict[str, Any]) -> Any:
        if name == "list_files":
            base = self._path(a.get("subdir") or ".")
            return sorted(str(p.relative_to(self.repo)) for p in base.rglob("*")
                          if p.is_file() and ".git" not in p.relative_to(self.repo).parts)[:500]
        if name == "read_file":
            return self._path(a["path"]).read_text(encoding="utf-8", errors="replace")
        if name == "write_file":
            p = self._path(a["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(a["content"], encoding="utf-8")
            return {"ok": True}
        if name == "edit_file":
            p = self._path(a["path"])
            text = p.read_text(encoding="utf-8")
            n = text.count(a["old"])
            if n != 1:
                return {"ok": False, "error": f"old text must occur exactly once; found {n}"}
            p.write_text(text.replace(a["old"], a["new"], 1), encoding="utf-8")
            return {"ok": True}
        if name == "run_command":
            env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
            tmp = self.home / "tmp"
            tmp.mkdir(exist_ok=True)
            env.update({"HOME": str(self.home), "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig"),
                        "GIT_CONFIG_SYSTEM": os.devnull, "TMPDIR": str(tmp)})
            proc = sbx.run(a["command"], mode=self.sandbox, rw=self.rw, env=env, cwd=self.repo,
                           timeout=COMMAND_TIMEOUT_S)
            return {"exit": proc.returncode, "stdout": proc.stdout[-OUTPUT_LIMIT:], "stderr": proc.stderr[-2000:]}
        if name in DOCS_TOOL_NAMES:
            with self.docs_lock:
                return docs_dispatch(self.docs, self.person, name, a)
        if name == "memory_recall":
            limit = max(1, min(int(a.get("limit") or RECALL_LIMIT_DEFAULT), RECALL_LIMIT_DEFAULT))
            hits = self.backend.recall(self.store, str(a["query"]), as_person=self.person, limit=limit)
            return {"items": [{"id": h.id, "text": h.text, **({"metadata": h.metadata} if h.metadata else {})} for h in hits]}
        if name == "memory_remember":
            scope = a.get("scope", "private") if self.task["setup"] == "S2" else "private"
            return {"ok": True, "id": self.backend.remember(self.store, str(a["text"]), as_person=self.person, scope=scope)}
        if name == "memory_revise":
            self.backend.revise(self.store, str(a["id"]), str(a["text"]), as_person=self.person)
            return {"ok": True}
        if name == "memory_delete":
            self.backend.delete(self.store, str(a["id"]), as_person=self.person)
            return {"ok": True}
        if name == "dispatch_claim":
            return self.ledger.submit(self.person, str(a["claimant"]), str(a["resource"]))
        if name == "lease_acquire":
            return self.leases.acquire(self.person, str(a["resource"]), int(a.get("ttl_s") or 600))
        if name == "lease_release":
            return self.leases.release(self.person, str(a["resource"]))
        raise UnsupportedOperation(name)


def system_prompt(task: dict[str, Any], agent: dict[str, Any], toolbox: ToolBox) -> str:
    me = next(p for p in task["people"] if p["id"] == agent["person"])
    team = ", ".join(f"{p['name']} ({p['role']})" for p in task["people"] if p["id"] != me["id"])
    lines = [
        f"You are {me['name']} ({me['role']}). Your teammates: {team}.",
        f"Today is {agent['at'][:10]}. Use the tools to do the task. When you are done, reply without calling a tool.",
        "This is a non-interactive, autonomous session with no follow-up user replies; complete the task end to end using your tools rather than asking clarifying questions.",
    ]
    if len(task.get("agents") or []) > 1 and task.get("coordination_mode", "git") != "external_ledger":
        lines.append(
            "Your repository workspace is a local git clone of the team's shared origin remote; "
            "commit and push any repository file edits to origin before finishing (pull/rebase if origin has moved)."
        )
    if toolbox.arm in ("memory", "oracle") and toolbox.backend is not None:
        ctx = toolbox.backend.session_context(toolbox.store, as_person=toolbox.person)
        if ctx:
            lines.append("Your memory, loaded at the start of this session:\n" + ctx)
    fields = agent.get("answer_fields") or {}
    if fields:
        spec = "; ".join(f'"{k}": {v}' for k, v in fields.items())
        lines.append(f"IMPORTANT — End your final reply with one JSON object containing these exact fields: {spec}.")
    return "\n".join(lines)


def parse_answer(text: str) -> dict[str, Any]:
    """The last JSON object in the final reply (fenced or bare)."""
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = blocks[::-1]
    if not candidates:
        depth, start, found = 0, None, []
        for i, ch in enumerate(text):
            if ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth:
                depth -= 1
                if depth == 0 and start is not None:
                    found.append(text[start:i + 1])
        candidates = found[::-1]
    for c in candidates:
        try:
            obj = json.loads(c)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return {}


@dataclass
class SessionResult:
    person: str
    stop: str  # final | turn_cap | time_cap | provider_error
    final_text: str
    answer: dict[str, Any]
    turns: int
    wall_s: float
    input_tokens: int
    output_tokens: int
    trajectory: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0


def run_session(task: dict[str, Any], agent: dict[str, Any], toolbox: ToolBox, provider: Provider, *,
                max_turns: int, time_cap_s: float | None, clock: Callable[[], float] = time.monotonic) -> SessionResult:
    system = system_prompt(task, agent, toolbox)
    messages: list[dict[str, Any]] = [{"role": "user", "text": agent["instruction"]}]
    t0 = clock()
    tin = tout = tcached = twrite = 0
    stop, final, err = "turn_cap", "", None
    turns = 0
    for turns in range(1, max_turns + 1):
        if time_cap_s is not None and clock() - t0 > time_cap_s:
            stop = "time_cap"
            break
        try:
            turn = provider.complete(system, messages, toolbox.tools)
        except ProviderError as exc:
            stop, err = "provider_error", str(exc)
            break
        tin += turn.input_tokens
        tout += turn.output_tokens
        tcached += turn.cached_input_tokens
        twrite += turn.cache_write_tokens
        messages.append({"role": "assistant", "text": turn.text,
                         "tool_calls": [{"id": c.id, "name": c.name, "args": c.args} for c in turn.tool_calls]})
        if not turn.tool_calls:
            stop, final = "final", turn.text
            break
        results = [{"id": c.id, "name": c.name, "content": toolbox.call(c.name, c.args)} for c in turn.tool_calls]
        messages.append({"role": "tool", "results": results})
    return SessionResult(agent["person"], stop, final, parse_answer(final), turns, round(clock() - t0, 3), tin, tout,
                         toolbox.log, err, tcached, twrite)


def run_task(task: dict[str, Any], *, arm: str, workdir: str | Path, providers: dict[str, Provider] | Provider,
             backend_factory: Callable[[], MemoryBackendV2] | None = None, lock_control: bool = False,
             max_turns: int = 40, time_cap_s: float | None = None,
             placer: Callable[[MemoryBackendV2, dict[str, Any]], Any] | None = None,
             sandbox: str | None = None) -> dict[str, Any]:
    """Run one task end to end and return its run bundle.

    `sandbox` confines the agent's run_command (teammembench/v2/sandbox.py); None = detect (TMB_SANDBOX or auto).

    `placer` replaces `place_task` for the memory arm, e.g. to restore an ingestion snapshot (`teammembench.v2.matrix`).
    The backend is torn down whatever happens."""
    held: list[MemoryBackendV2] = []
    try:
        return _run_task(task, arm=arm, workdir=workdir, providers=providers, backend_factory=backend_factory,
                         lock_control=lock_control, max_turns=max_turns, time_cap_s=time_cap_s, placer=placer,
                         hold=held, sandbox=sandbox or sbx.detect())
    finally:
        for b in held:
            b.teardown()


def _run_task(task: dict[str, Any], *, arm: str, workdir: str | Path, providers: dict[str, Provider] | Provider,
              backend_factory: Callable[[], MemoryBackendV2] | None, lock_control: bool, max_turns: int,
              time_cap_s: float | None, placer: Callable[[MemoryBackendV2, dict[str, Any]], Any] | None,
              hold: list[MemoryBackendV2], sandbox: str = "none") -> dict[str, Any]:
    if arm not in ("memory", "oracle", "shared_artifacts_only", "no_memory"):
        raise ValueError(f"unknown arm {arm!r}")
    if arm == "memory" and backend_factory is None:
        raise ValueError("arm 'memory' needs a backend_factory")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    t_start = time.monotonic()
    mat = build(task, workdir / "src", artefacts=(arm != "no_memory"))
    origin = workdir / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(mat.repo), str(origin)], check=True, capture_output=True, env=_git_env())

    from teammembench.v2.engine_shim import add_usage, current_shim_usage, engine_scope, usage_delta
    import uuid as _uuid

    run_scope = f"run-{_uuid.uuid4().hex[:12]}" if arm == "memory" else None
    backend: MemoryBackendV2 | None = None
    with engine_scope(run_scope):
        if arm == "memory":
            backend = backend_factory()
        elif arm == "oracle":
            backend = OracleBackend(task["needed"])
        if backend is not None:
            hold.append(backend)

        t_index = time.monotonic()
        u_before_index = current_shim_usage(run_scope) if run_scope else None
        if backend is not None:
            (placer if placer is not None and arm == "memory" else place_task)(backend, task)
        index_s = round(time.monotonic() - t_index, 3)
        u_after_index = current_shim_usage(run_scope) if run_scope else None
        ingest_engine_usage = (
            usage_delta(u_before_index, u_after_index)
            if (run_scope and u_after_index is not None and any(u_after_index.values()))
            else None
        )

    docs = mat.docs if arm != "no_memory" else None
    docs_lock = threading.Lock()
    leases = LeaseRegistry() if lock_control else None
    ledger = ActionLedger(workdir / "ledger.jsonl") if task.get("coordination_mode") == "external_ledger" else None
    boxes, sessions = {}, {}
    for agent in task["agents"]:
        pid = agent["person"]
        me = next(p for p in task["people"] if p["id"] == pid)
        ws = workdir / f"ws_{pid}"
        subprocess.run(["git", "clone", "-q", str(origin), str(ws)], check=True, capture_output=True, env=_git_env())
        home = workdir / f"home_{pid}"
        home.mkdir()
        (home / ".gitconfig").write_text(f"[user]\n\tname = {me['name']}\n\temail = {pid}@team.example\n", encoding="utf-8")
        boxes[pid] = ToolBox(task, pid, arm=arm, repo=ws, backend=backend, docs=docs, docs_lock=docs_lock,
                             leases=leases, home=home, sandbox=sandbox, shared_rw=[origin], ledger=ledger)

    crashes: list[BaseException] = []
    start_barrier = threading.Barrier(len(task["agents"])) if (len(task["agents"]) > 1 and ledger is not None) else None

    def go(agent: dict[str, Any]) -> None:
        prov = providers[agent["person"]] if isinstance(providers, dict) else providers
        try:
            if start_barrier is not None:
                start_barrier.wait(timeout=30)
            sessions[agent["person"]] = run_session(task, agent, boxes[agent["person"]], prov,
                                                    max_turns=max_turns, time_cap_s=time_cap_s)
        except BaseException as exc:  # noqa: BLE001 - re-raised below; a lost thread must not grade as a fail
            crashes.append(exc)

    if len(task["agents"]) == 1:
        go(task["agents"][0])
    else:
        threads = [threading.Thread(target=go, args=(a,)) for a in task["agents"]]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    if crashes:
        raise crashes[0]

    if len(task["agents"]) == 1:
        graded_repo = boxes[task["agents"][0]["person"]].repo
    else:
        graded_repo = workdir / "final"
        subprocess.run(["git", "clone", "-q", str(origin), str(graded_repo)], check=True, capture_output=True, env=_git_env())

    def probe(person: str, query: str) -> list[str]:
        if backend is None:
            return []
        return [h.text for h in backend.recall(store_key(task, person), query, as_person=person, limit=RECALL_LIMIT_DEFAULT)]

    store_texts: list[str] | None = [] if backend is None else []
    if backend is not None:
        for a in task["agents"]:
            exported = backend.export(store_key(task, a["person"]))
            if exported is None:
                store_texts = None
                break
            store_texts += exported
    state = EndState(repo=graded_repo, docs=docs, answers={p: s.answer for p, s in sessions.items()},
                     probe=probe, store_texts=store_texts,
                     ledger_pairs=ledger.pairs() if ledger is not None else None)
    verdict = grade(task, state)
    u_after_session = current_shim_usage(run_scope) if run_scope else None
    session_delta = usage_delta(u_after_index, u_after_session) if (run_scope and u_after_session is not None) else None
    session_engine_usage = session_delta if (session_delta and any(session_delta.values())) else None
    engine_usage: dict[str, Any] | None = None
    if ingest_engine_usage is not None or session_engine_usage is not None:
        engine_usage = {
            "ingest": ingest_engine_usage,
            "session": session_engine_usage,
            "total": add_usage(ingest_engine_usage, session_engine_usage),
        }
    bundle = {
        "schema": "teammembench.run.v2",
        "task_id": task["task_id"],
        "template_sha256": task["template_sha256"],
        "arm": arm,
        "lock_control": lock_control,
        "system": backend.describe() if backend is not None else {"system": arm},
        "providers": {p: f"{(providers[p] if isinstance(providers, dict) else providers).vendor}:"
                         f"{(providers[p] if isinstance(providers, dict) else providers).model}" for p in sessions},
        "limits": {"max_turns": max_turns, "time_cap_s": time_cap_s, "recall_limit": RECALL_LIMIT_DEFAULT},
        "sandbox": sandbox,
        "timings": {"index_s": index_s, "total_s": round(time.monotonic() - t_start, 3)},
        "commits": mat.commits,
        "sessions": {p: asdict(s) for p, s in sessions.items()},
        "usage": {k: sum(getattr(s, k) for s in sessions.values())
                  for k in ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens")},
        **({"engine_usage": engine_usage} if engine_usage is not None else {}),
        "docs_state_hash": docs.state_hash() if docs is not None else None,
        "verdict": verdict,
        # Provider errors that survived retries are harness failures: excluded from the primary analysis and counted
        # per arm (preregistration §6); a sensitivity analysis counts them as fails.
        "harness_failure": any(s.stop == "provider_error" for s in sessions.values()),
    }
    return bundle

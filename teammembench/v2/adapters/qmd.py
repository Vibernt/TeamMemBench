"""
SYSTEM: qmd   PACKAGE: @tobilu/qmd from npm (tobi/qmd; pin at freeze; developed against 2.9.0)   SETUPS: S1, S3
SETTINGS SOURCE: qmd's README (https://github.com/tobi/qmd#readme): `qmd collection add`, `qmd context add`,
  `qmd update`, `qmd embed`, and `qmd query` ("Hybrid search with re-ranking (best quality)") with `--json` for agents.
  Everything else is qmd's default: default chunking (regex, ~900 tokens, 15% overlap), default candidate limit,
  default min-score, and qmd's own default local GGUF models for embedding, reranking and query expansion (the URIs
  qmd resolves at run time are recorded in `describe()["models"]`; none are named here). The memory engine config
  (TMB_EXTRACTOR / TMB_EMBEDDER) is NOT used: the spec gives each system its recommended embedding model, and qmd
  runs its own local models through node-llama-cpp.
LAYOUT: one qmd project-local index per store (a person's own memory), created with `qmd init` in
  `<root>/<namespace>/<store>/`: `.qmd/index.yml` (config) and `.qmd/index.sqlite` (documents, FTS5, vectors, LLM cache).
  One collection, `memory`, over `<store>/memory/` with contexts `notes` ("Memory records") and `sessions`
  ("Conversation transcripts"), as the README recommends adding context. Each record is one Markdown file
  `memory/notes/<record_id>.md` (id percent-encoded) holding `Item.text` exactly as handed over (structured header +
  body, or raw body), preceded by a `qmd.metadata` front-matter block with the envelope fields: qmd's native typed
  metadata, which it indexes, filters on and returns with each result. qmd keeps front matter as ordinary searchable
  content, so it is part of the text qmd indexes and returns.
CONVERSATIONS: qmd has no conversation ingestion; it indexes Markdown transcripts (meeting transcripts are a README use
  case). `ingest_session` writes one file `memory/sessions/<session_id>.md`, one `Name (at): text` line per message.
RECALL: `qmd query --json --full -n <limit> -- <query>` (query expansion + BM25 + vector search, RRF fusion, LLM
  reranking). Hits are qmd's JSON results in qmd's order: id = the file name (the record or session id), text = the
  `body` qmd returns, metadata = every other field qmd returns (docid, score, file, line, title, context, metadata).
CHANGES: qmd indexes files, so changes are file edits: supersede (and expire with new text) and `revise` rewrite the
  file's text under its unchanged front matter; delete and `delete` remove the file. Writes are followed by qmd's
  re-index (`qmd update`, then `qmd cleanup` after an overwrite or deletion, then `qmd embed`) before the next read.
DEPARTURES:
  1. Re-indexing runs once before the next read (recall, export, snapshot) instead of after every single write — one
     `update`/`embed` per batch rather than per record — none on results: every read sees an up-to-date index.
  2. `qmd cleanup` after an overwrite or deletion — `qmd update` only marks a removed or replaced file inactive and
     keeps its text in the index until cleanup — deleted text really leaves the index (X8); cleanup also clears qmd's
     cached query-expansion and rerank responses, which costs recomputation, not quality.
  3. `--full` on recall (default: a ~300-character snippet) — the agent needs the whole record, structured header
     included, as every other system returns it — longer recall results.
  4. `expire` without new text is a no-op — plain files have no validity window (valid_to is in the metadata and
     the structured header).
  5. Only with TMB_QMD_SEARCH=search: `qmd search` (BM25 only, no models) instead of `qmd query` — for machines without
     qmd's models; marked `test_only` in `describe()`, never scored.
ISOLATION: each store's config and index are its own (`qmd init` project-local index; INDEX_PATH and QMD_CONFIG_DIR
  are set to the same files, and every command runs with the store as its working directory), so nothing touches
  `~/.config/qmd` or `~/.cache/qmd/index.sqlite`. Only the model cache (XDG_CACHE_HOME/qmd/models, or
  TMB_QMD_CACHE_HOME/qmd/models) is shared, read-only in practice. All files live under `<root>/<namespace>`;
  teardown removes only that. `CI` is removed from qmd's environment (it disables qmd's LLM operations).
SNAPSHOT: the store folders are copied whole (Markdown files plus `.qmd/index.sqlite` with its vectors and LLM cache).
  `restore` copies them back, points the collection's path in `index.yml` at the new folder, and runs `qmd update`
  (content hashes are unchanged, so nothing is re-indexed) and `qmd embed` (nothing pending, so no model is loaded).
MODELS: qmd downloads its three GGUF models from huggingface.co on first use into the model cache; `qmd pull` fetches
  them ahead of time. In query mode provision checks the cache with qmd's own model resolution and stops with the
  missing files listed, because qmd otherwise waits on the download.
UNSUPPORTED: S2 (single-user local index; see the setup table).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from teammembench.v2.backend import (
    Departure,
    Hit,
    Item,
    MemoryBackendV2,
    Message,
    UnsupportedOperation,
)

COLLECTION = "memory"
_FM_START = "---\nqmd:\n  metadata:\n"
_KEY_OK = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_URI = re.compile(r"^qmd://[^/]+/(notes|sessions)/(.+)\.md$")
MODES = ("query", "search")

# qmd's own model resolution (dist/llm.js), run with the store's environment: which model files the active config
# needs and whether a valid GGUF is cached for each, the same check `qmd doctor` makes.
_MODEL_PROBE = r"""
const l = await import(process.env.TMB_QMD_LLM_URL);
const fs = await import('node:fs'); const path = await import('node:path');
const dir = l.DEFAULT_MODEL_CACHE_DIR; const out = {};
for (const [role, uri] of Object.entries(l.resolveModels(undefined))) {
  const file = uri.split('/').pop(); let found = null;
  if (fs.existsSync(dir)) for (const e of fs.readdirSync(dir)) {
    if (e.endsWith('.gguf') && e.includes(file) && l.inspectGgufFile(path.join(dir, e)).valid) found = path.join(dir, e);
  }
  out[role] = {uri, file, path: found};
}
console.log(JSON.stringify({cache_dir: dir, models: out}));
"""


class QmdModelsMissing(RuntimeError):
    """qmd's local models are not in its model cache (qmd would otherwise block on the download)."""


def _fname(record_id: str) -> str:
    name = quote(record_id, safe="")
    if name.startswith("."):  # qmd's globbing skips dot-files
        name = "%2E" + name[1:]
    return name + ".md"


def _yaml_value(v: Any) -> str | None:
    if isinstance(v, bool) or (isinstance(v, (int, float)) and not isinstance(v, bool)):
        return json.dumps(v)
    if isinstance(v, str) and v != "":
        return json.dumps(v, ensure_ascii=True)  # a JSON string is a valid YAML double-quoted scalar
    if isinstance(v, (list, tuple)):
        items = [x for x in v if isinstance(x, str) and x != ""]
        if items:
            return "[" + ", ".join(json.dumps(x, ensure_ascii=True) for x in items) + "]"
    return None


def front_matter(meta: dict[str, Any]) -> str:
    """qmd's native typed metadata block (README "Metadata Filtering"); empty fields are left out."""
    lines = []
    for k, v in meta.items():
        val = _yaml_value(v)
        if val is not None and _KEY_OK.match(str(k)):
            lines.append(f"    {k}: {val}\n")
    return _FM_START + "".join(lines) + "---\n" if lines else ""


def split_front_matter(content: str) -> tuple[str, str]:
    if content.startswith(_FM_START):
        end = content.find("\n---\n", len(_FM_START) - 1)
        if end != -1:
            return content[:end + 5], content[end + 5:]
    return "", content


def find_qmd() -> str | None:
    return os.environ.get("QMD_BIN") or shutil.which("qmd")


class QmdBackend(MemoryBackendV2):
    SYSTEM = "qmd"
    PACKAGE = "@tobilu/qmd (npm)"
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None, engine: Any = None,
                 mode: str | None = None, qmd_bin: str | None = None, timeout_s: float = 1800.0) -> None:
        # `engine` is accepted for a uniform constructor and ignored: qmd runs its own local models.
        self._bin = qmd_bin or find_qmd()
        if not self._bin:
            raise ImportError("qmd is not installed: npm install -g @tobilu/qmd (or set QMD_BIN)")
        self._pkg = Path(os.path.realpath(self._bin)).parent.parent
        self.VERSION = self._read_version()
        self.mode = (mode or os.environ.get("TMB_QMD_SEARCH") or "query").strip()
        if self.mode not in MODES:
            raise ValueError(f"TMB_QMD_SEARCH must be one of {MODES}, got {self.mode!r}")
        self._own_tmp = root is None
        base = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-qmd-"))
        self._base = base
        self._root = (base / (namespace or uuid.uuid4().hex[:12])).resolve()
        self._cache_home = os.environ.get("TMB_QMD_CACHE_HOME") or None
        self._timeout = timeout_s
        self._lock = threading.RLock()
        self._dirty: set[str] = set()
        self._cleanup: set[str] = set()
        self._models_ok = False
        self.departures = [
            Departure("re-index once before the next read, not after every write",
                      "one qmd update/embed per batch instead of per record", "none: every read sees a current index"),
            Departure("qmd cleanup after an overwrite or deletion",
                      "qmd update keeps a removed or replaced file's text as inactive content until cleanup",
                      "deleted text leaves the index; qmd's LLM response cache is cleared (recomputation only)"),
            Departure("--full on recall (default is a snippet)", "the agent needs the whole record and its header",
                      "longer recall results"),
            Departure("expire without new text is a no-op", "plain files have no validity window",
                      "valid_to stays in the metadata and the structured header"),
        ]
        if self.mode == "search":
            self.departures.append(Departure(
                "qmd search (BM25 only) instead of qmd query (TMB_QMD_SEARCH=search)",
                "qmd's local models are not available on this machine",
                "no vectors, query expansion or reranking; FTS5 requires every query term; test only, never scored"))

    # ---------------------------------------------------------------- qmd plumbing

    def _read_version(self) -> str:
        try:
            return json.loads((self._pkg / "package.json").read_text(encoding="utf-8"))["version"]
        except (OSError, ValueError, KeyError):
            out = subprocess.run([self._bin, "--version"], capture_output=True, text=True, timeout=60, check=False).stdout
            return out.strip().split()[-1] if out.strip() else ""

    def _dir(self, store: str) -> Path:
        if store == "shared":
            raise UnsupportedOperation("qmd has no shared-server setup (S2): it is a single-user local index")
        return self._root / quote(store, safe="")

    def _env(self, d: Path | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("CI", None)  # qmd's LlamaCpp wrapper disables real model calls when CI is set
        env["NO_COLOR"] = "1"
        for k, v in (("LLAMA_LOG_LEVEL", "error"), ("GGML_LOG_LEVEL", "error"), ("GGML_BACKEND_SILENT", "1")):
            env.setdefault(k, v)  # qmd's own quiet settings for machine-read stdout (bin/qmd sets them for `mcp`)
        if d is not None:
            env["PWD"] = str(d)  # qmd resolves relative paths and `qmd init` against $PWD, not the process cwd
            env["INDEX_PATH"] = str(d / ".qmd" / "index.sqlite")
            env["QMD_CONFIG_DIR"] = str(d / ".qmd")
        else:
            env.pop("INDEX_PATH", None)
            env.pop("QMD_CONFIG_DIR", None)
        if self._cache_home:
            env["XDG_CACHE_HOME"] = self._cache_home
        return env

    def _qmd(self, store: str, *args: str, timeout: float | None = None) -> str:
        d = self._dir(store)
        try:
            p = subprocess.run([self._bin, *args], cwd=d, env=self._env(d), capture_output=True, text=True,
                               timeout=timeout or self._timeout, check=False)
        except subprocess.TimeoutExpired as e:
            raise RuntimeError(f"qmd {args[0]} timed out after {e.timeout}s in {d}") from e
        if p.returncode != 0:
            raise RuntimeError(f"qmd {' '.join(args[:1])} failed ({p.returncode}): {(p.stderr or p.stdout)[-2000:]}")
        return p.stdout

    def model_status(self) -> dict[str, Any]:
        """qmd's own resolution of its three models and their cached files (path None = not downloaded)."""
        node = shutil.which("node")
        llm = self._pkg / "dist" / "llm.js"
        if not node or not llm.exists():
            return {"error": "cannot inspect qmd's model cache (node or dist/llm.js missing)"}
        env = self._env()
        env["TMB_QMD_LLM_URL"] = llm.as_uri()
        p = subprocess.run([node, "--input-type=module", "-e", _MODEL_PROBE], env=env, capture_output=True,
                           text=True, timeout=120, check=False)
        if p.returncode != 0:
            return {"error": p.stderr[-500:]}
        return json.loads(p.stdout)

    def models_present(self) -> bool:
        st = self.model_status()
        return "models" in st and all(m["path"] for m in st["models"].values())

    def _require_models(self) -> None:
        if self.mode != "query" or self._models_ok:
            return
        st = self.model_status()
        if "models" not in st:
            raise QmdModelsMissing(st.get("error", "cannot inspect qmd's model cache"))
        missing = [f"{role}: {m['uri']}" for role, m in st["models"].items() if not m["path"]]
        if missing:
            raise QmdModelsMissing(
                f"qmd's local models are missing from {st['cache_dir']}: {'; '.join(missing)}. Run `qmd pull` where "
                "huggingface.co is reachable (same XDG_CACHE_HOME / TMB_QMD_CACHE_HOME), or set "
                "TMB_QMD_SEARCH=search for the BM25-only test mode.")
        self._models_ok = True

    def _refresh(self, store: str) -> None:
        """qmd's re-index after file writes: update, cleanup (after overwrites/deletions), embed (query mode)."""
        with self._lock:
            if store not in self._dirty:
                return
            self._qmd(store, "update")
            if store in self._cleanup:
                self._qmd(store, "cleanup")
            if self.mode == "query":
                self._require_models()
                self._qmd(store, "embed")
            self._dirty.discard(store)
            self._cleanup.discard(store)

    def _write(self, store: str, sub: str, record_id: str, text: str, *, replaced: bool = False) -> None:
        p = self._dir(store) / COLLECTION / sub / _fname(record_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        with self._lock:
            self._dirty.add(store)
            if replaced:
                self._cleanup.add(store)

    def _find(self, store: str, record_id: str) -> Path:
        for sub in ("notes", "sessions"):
            p = self._dir(store) / COLLECTION / sub / _fname(record_id)
            if p.is_file():
                return p
        raise KeyError(record_id)

    def _replace_text(self, store: str, record_id: str, text: str) -> None:
        p = self._find(store, record_id)
        fm, _ = split_front_matter(p.read_text(encoding="utf-8"))
        self._write(store, p.parent.name, record_id, fm + text, replaced=True)

    def _remove(self, store: str, record_id: str) -> None:
        self._find(store, record_id).unlink()
        with self._lock:
            self._dirty.add(store)
            self._cleanup.add(store)

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        for s in stores:
            d = self._dir(s)
            for sub in ("notes", "sessions"):
                (d / COLLECTION / sub).mkdir(parents=True, exist_ok=True)
            if not (d / ".qmd" / "index.yml").exists():
                self._qmd(s, "init")
                if not (d / ".qmd" / "index.yml").exists():
                    raise RuntimeError(f"qmd init did not create its index in {d}")
                self._qmd(s, "collection", "add", f"./{COLLECTION}", "--name", COLLECTION)
                self._qmd(s, "context", "add", f"qmd://{COLLECTION}/notes", "Memory records")
                self._qmd(s, "context", "add", f"qmd://{COLLECTION}/sessions", "Conversation transcripts")
        self._require_models()

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        for it in items:
            self._write(store, "notes", it.record_id, front_matter(dict(it.envelope or {})) + it.text)
        return [it.record_id for it in items]

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        meta: dict[str, Any] = {"record_id": session_id, "source": "chat",
                                "authors": sorted({m.by for m in messages if m.by})}
        if messages:
            meta["written_at"] = messages[0].at
        body = "\n".join(f"{m.name} ({m.at}): {m.text}" for m in messages) + "\n"
        self._write(store, "sessions", session_id, front_matter(meta) + body)

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op == "delete":
            self._remove(store, target_id)
        elif op in ("supersede", "expire"):
            self._find(store, target_id)
            if text is not None:
                self._replace_text(store, target_id, text)
        else:
            raise UnsupportedOperation(op)

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        self._dir(store)
        if not query or not query.strip() or limit <= 0:
            return []  # qmd rejects an empty query with a usage error
        self._refresh(store)
        if self.mode == "query":
            self._require_models()
        out = self._qmd(store, self.mode, "--json", "--full", "-n", str(int(limit)), "--", query)
        hits = []
        for row in _parse_json(out)[:limit]:
            m = _URI.match(str(row.get("file", "")))
            rid = unquote(m.group(2)) if m else str(row.get("file", ""))
            hits.append(Hit(rid, str(row.get("body", row.get("snippet", ""))),
                            {k: v for k, v in row.items() if k not in ("body", "snippet")}))
        return hits

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        with self._lock:
            n = 1
            while True:
                rid = f"m{n}-{as_person}"
                try:
                    self._find(store, rid)
                except KeyError:
                    break
                n += 1
            self._write(store, "notes", rid,
                        front_matter({"record_id": rid, "author": as_person, "scope": scope, "source": "agent"}) + text)
        return rid

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        self._replace_text(store, record_id, text)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        self._remove(store, record_id)

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        """Every file's content, plus any other text qmd's index still holds (its `content` table)."""
        d = self._dir(store)
        if not d.exists():
            return []
        self._refresh(store)
        files = [p.read_text(encoding="utf-8") for p in sorted((d / COLLECTION).rglob("*.md"))]
        out, seen = list(files), set(files)
        db = d / ".qmd" / "index.sqlite"
        if db.exists():
            con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
            try:
                for (doc,) in con.execute("SELECT doc FROM content ORDER BY hash"):
                    if doc not in seen:
                        out.append(doc)
                        seen.add(doc)
            finally:
                con.close()
        return out

    # ---------------------------------------------------------------- pipeline side

    def _stores(self) -> list[str]:
        if not self._root.exists():
            return []
        return sorted(unquote(p.name) for p in self._root.iterdir() if (p / ".qmd").is_dir())

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        stores = self._stores()
        for s in stores:
            self._refresh(s)
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        shutil.copytree(self._root, dest / "files")
        (dest / "qmd.json").write_text(json.dumps({
            "version": self.VERSION, "mode": self.mode,
            "stores": {s: str(self._dir(s) / COLLECTION) for s in stores}}), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        man = json.loads((src / "qmd.json").read_text(encoding="utf-8"))
        shutil.rmtree(self._root, ignore_errors=True)
        self._root.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src / "files", self._root)
        for s, old in man["stores"].items():
            yml = self._dir(s) / ".qmd" / "index.yml"
            cfg = yml.read_text(encoding="utf-8")
            new = str(self._dir(s) / COLLECTION)
            if old != new:
                if old not in cfg:
                    raise RuntimeError(f"snapshot config for {s!r} does not name its collection path")
                yml.write_text(cfg.replace(old, new), encoding="utf-8")
            with self._lock:
                self._dirty.add(s)
        self.provision(task, stores)
        for s in man["stores"]:
            self._refresh(s)  # update finds unchanged hashes; embed finds nothing pending

    def describe(self) -> dict[str, Any]:
        d = {**super().describe(), "search_command": f"qmd {self.mode} --json --full -n <limit>",
             "engine": "not used: qmd runs its own local GGUF models (embedding, reranking, query expansion)",
             "layout": "qmd project-local index per store (qmd init), one collection over Markdown files"}
        if self.mode == "query":
            d["models"] = self.model_status()
        else:
            d["test_only"] = True
        return d

    def teardown(self) -> None:
        shutil.rmtree(self._root, ignore_errors=True)
        if self._own_tmp:
            shutil.rmtree(self._base, ignore_errors=True)


def _parse_json(out: str) -> list[dict[str, Any]]:
    """qmd prints one JSON array (`JSON.stringify(results, null, 2)`); native llama.cpp log lines may precede it."""
    s = out.strip()
    if not s:
        return []
    try:
        data = json.loads(s)
    except ValueError:
        data = None
        lines = s.splitlines()
        for i, line in enumerate(lines):
            if line.strip() in ("[", "[]"):
                try:
                    data, _ = json.JSONDecoder().raw_decode("\n".join(lines[i:]))
                    break
                except ValueError:
                    continue
        if data is None:
            raise RuntimeError(f"qmd returned no JSON: {s[:500]}") from None
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

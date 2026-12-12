"""
SYSTEM: flat_md_rg   PACKAGE: plain Markdown files + ripgrep (`rg`, pin the binary version at freeze)   SETUPS: S1, S3
SETTINGS SOURCE: the common practice of keeping notes as one Markdown file each and searching them with ripgrep; no
  index, no embeddings, no LLM.
LAYOUT: one folder per store (a person's own notes). `notes/<id>.md` holds one record's text exactly as handed over
  (structured header included in the structured variant); `sessions/<id>.md` holds a raw conversation, one
  `Name (time): text` line per message, as a chat log saved to Markdown.
RECALL: the query is split into words (3+ characters, lowercased, minus a short stopword list); `rg -i -l` lists the
  files containing any word; files are ranked by how many distinct query words they contain, then by total
  occurrences, then by path. The whole file is returned. Python does the same search when `rg` is missing (recorded
  in `describe()`); both give the same ranking.
DEPARTURES:
  1. `expire` without new text is a no-op: plain files have no validity windows (the structured header carries
     valid_to in the text, as for every system).
  2. Ranking is done in Python over the files `rg` lists, so results do not depend on rg's output order.
UNSUPPORTED: S2 (a shared notes folder is S1 through git; see the setup table).
MAINTAINER REVIEW: not applicable (no upstream project).

SYSTEM: harness_auto_md   PACKAGE: the agent-harness auto-memory convention (MEMORY.md index plus topic files)
  SETUPS: S1, S3
SETTINGS SOURCE: the convention shipped by current coding-agent harnesses: a per-user MEMORY.md whose first 200 lines
  (and at most 25 KB) are loaded into the agent's context at session start, with detail kept in topic files the agent
  searches or reads on demand.
LAYOUT: as flat_md_rg, plus `MEMORY.md`: one line per record, `- [<id>] <text collapsed to 200 characters>`, in the
  order records were written. Revising a record rewrites its line; deleting it removes the line.
SESSION CONTEXT: `session_context()` returns the first 200 lines / 25,000 bytes of MEMORY.md, with a truncation note
  when cut, and the harness appends it to the system prompt (`v2/ADAPTER_SPEC.md` §3). Recall searches topic files and
  conversations as flat_md_rg does.
DEPARTURES: as flat_md_rg; index lines are written by the adapter, not by an agent summarising, so every system sees
  the same index for the same records.
MAINTAINER REVIEW: not applicable.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.parse import quote, unquote
import uuid

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation

STOPWORDS = frozenset("""
the and for with what which that this from are was were how does did has have had not but you your our their
its into onto about over than then them they who whom whose when where why will would can could should shall
all any each per via use used using get got set
""".split())


def query_words(query: str) -> list[str]:
    seen: list[str] = []
    for w in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", query.lower()):
        if w not in STOPWORDS and w not in seen:
            seen.append(w)
    return seen[:16]


def _rg_version() -> str | None:
    rg = shutil.which("rg")
    if not rg:
        return None
    try:
        out = subprocess.run([rg, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return out.splitlines()[0] if out else None


class FlatMdRgBackend(MemoryBackendV2):
    SYSTEM = "flat_md_rg"
    PACKAGE = "markdown files + ripgrep"
    departures = [
        Departure("expire without new text is a no-op", "plain files have no validity windows",
                  "valid_to is still in the structured header text"),
        Departure("ranking in Python over the files rg lists", "rg's output order is not a ranking", "none on recall"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None, use_rg: bool = True) -> None:
        self._root = Path(root or tempfile.mkdtemp(prefix=f"tmb-{self.SYSTEM}-")) / (namespace or uuid.uuid4().hex[:12])
        self._rg = shutil.which("rg") if use_rg else None
        self.VERSION = (_rg_version() if self._rg else None) or "python-search-fallback"
        self._n = 0

    # ---------------------------------------------------------------- files

    def _dir(self, store: str) -> Path:
        if store == "shared":
            raise UnsupportedOperation(f"{self.SYSTEM} has no shared-server setup (S2)")
        return self._root / quote(store, safe="")

    @staticmethod
    def _fname(record_id: str) -> str:
        return quote(record_id, safe="") + ".md"

    def _note(self, store: str, record_id: str) -> Path:
        return self._dir(store) / "notes" / self._fname(record_id)

    def _find(self, store: str, record_id: str) -> Path:
        for sub in ("notes", "sessions"):
            p = self._dir(store) / sub / self._fname(record_id)
            if p.exists():
                return p
        raise KeyError(record_id)

    def _files(self, store: str) -> list[Path]:
        d = self._dir(store)
        return sorted(p for sub in ("notes", "sessions") for p in (d / sub).glob("*.md")) if d.exists() else []

    def _write(self, store: str, record_id: str, text: str) -> None:
        p = self._note(store, record_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        self._on_write(store, record_id, text)

    def _remove(self, store: str, record_id: str) -> None:
        self._find(store, record_id).unlink()
        self._on_remove(store, record_id)

    def _on_write(self, store: str, record_id: str, text: str) -> None:  # index hook for harness_auto_md
        pass

    def _on_remove(self, store: str, record_id: str) -> None:
        pass

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        for s in stores:
            (self._dir(s) / "notes").mkdir(parents=True, exist_ok=True)
            (self._dir(s) / "sessions").mkdir(parents=True, exist_ok=True)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        for it in items:
            self._write(store, it.record_id, it.text)
        return [it.record_id for it in items]

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        p = self._dir(store) / "sessions" / self._fname(session_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(f"{m.name} ({m.at}): {m.text}" for m in messages) + "\n", encoding="utf-8")

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op == "delete":
            self._remove(store, target_id)
        elif op in ("supersede", "expire"):
            self._find(store, target_id)
            if text is not None:
                self._write(store, target_id, text)
        else:
            raise UnsupportedOperation(op)

    # ---------------------------------------------------------------- agent side

    def _candidates(self, store: str, words: list[str]) -> list[Path]:
        files = self._files(store)
        if not files or not words:
            return []
        if self._rg:
            pattern = "|".join(re.escape(w) for w in words)
            proc = subprocess.run([self._rg, "-i", "-l", "--no-messages", "-e", pattern, str(self._dir(store))],
                                  capture_output=True, text=True, timeout=60)
            return sorted({Path(line) for line in proc.stdout.splitlines() if line.endswith(".md")
                           and Path(line).name != "MEMORY.md"})
        rx = re.compile("|".join(re.escape(w) for w in words), re.I)
        return [p for p in files if rx.search(p.read_text(encoding="utf-8", errors="replace"))]

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        words = query_words(query)
        scored = []
        for p in self._candidates(store, words):
            low = p.read_text(encoding="utf-8", errors="replace").lower()
            counts = Counter({w: low.count(w) for w in words})
            distinct = sum(1 for w in words if counts[w])
            if distinct:
                scored.append((-distinct, -sum(counts.values()), str(p), p))
        scored.sort()
        out = []
        for *_, p in scored[:limit]:
            out.append(Hit(unquote(p.stem), p.read_text(encoding="utf-8", errors="replace"),
                           {"file": f"{p.parent.name}/{p.name}"}))
        return out

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        self._n += 1
        rid = f"m{self._n}-{as_person}"
        self._write(store, rid, text)
        return rid

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        self._find(store, record_id)
        self._write(store, record_id, text)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        self._remove(store, record_id)

    # ---------------------------------------------------------------- grading and pipeline side

    def export(self, store: str) -> list[str] | None:
        d = self._dir(store)
        if not d.exists():
            return []
        return [p.read_text(encoding="utf-8") for p in sorted(d.rglob("*.md"))]

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(self._root, dest / "files")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        shutil.rmtree(self._root, ignore_errors=True)
        shutil.copytree(Path(src) / "files", self._root)
        self.provision(task, stores)

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "search": "ripgrep" if self._rg else "python-search-fallback"}

    def teardown(self) -> None:
        shutil.rmtree(self._root, ignore_errors=True)


class HarnessAutoMdBackend(FlatMdRgBackend):
    SYSTEM = "harness_auto_md"
    PACKAGE = "MEMORY.md index + topic files (agent-harness convention)"
    MAX_LINES = 200
    MAX_BYTES = 25_000
    LINE_CHARS = 200
    departures = FlatMdRgBackend.departures + [
        Departure("index lines written by the adapter", "an agent-written index would differ per model",
                  "every model sees the same index for the same records"),
    ]

    def _index(self, store: str) -> Path:
        return self._dir(store) / "MEMORY.md"

    def _lines(self, store: str) -> list[str]:
        p = self._index(store)
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def _entry(self, record_id: str, text: str) -> str:
        return f"- [{record_id}] {' '.join(text.split())[:self.LINE_CHARS]}"

    def _on_write(self, store: str, record_id: str, text: str) -> None:
        prefix = f"- [{record_id}] "
        lines = self._lines(store)
        new = self._entry(record_id, text)
        for i, ln in enumerate(lines):
            if ln.startswith(prefix):
                lines[i] = new
                break
        else:
            lines.append(new)
        self._index(store).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _on_remove(self, store: str, record_id: str) -> None:
        prefix = f"- [{record_id}] "
        lines = [ln for ln in self._lines(store) if not ln.startswith(prefix)]
        self._index(store).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    def session_context(self, store: str, *, as_person: str) -> str | None:
        lines = self._lines(store)
        if not lines:
            return None
        kept, size = [], 0
        for ln in lines:
            b = len(ln.encode("utf-8")) + 1
            if len(kept) >= self.MAX_LINES or size + b > self.MAX_BYTES:
                break
            kept.append(ln)
            size += b
        if len(kept) < len(lines):
            kept.append(f"[MEMORY.md continues: {len(lines) - len(kept)} more entries not loaded; use memory_recall]")
        return "\n".join(kept)

    def export(self, store: str) -> list[str] | None:
        # MEMORY.md lines are copies of record text; topic files and conversations are the records themselves.
        d = self._dir(store)
        if not d.exists():
            return []
        out = [p.read_text(encoding="utf-8") for p in self._files(store)]
        if self._index(store).exists():
            out.append(self._index(store).read_text(encoding="utf-8"))
        return out

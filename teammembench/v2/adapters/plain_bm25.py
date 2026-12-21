"""
SYSTEM: plain_bm25   PACKAGE: in-harness standard Okapi BM25 (Robertson et al. 1995; k1=1.5, b=0.75)   SETUPS: S1, S2, S3
SETTINGS SOURCE: Standard Okapi BM25 (k1 = 1.5, b = 0.75) with positive Lucene/Robertson-Spärck Jones IDF
  `ln(1 + (N - df + 0.5) / (df + 0.5))` over lowercase alphanumeric tokens (`[a-z0-9]+`). Zero neural models, zero
  embeddings, zero LLM extraction calls, and zero external API keys (GroupMemBench non-neural lexical baseline).
INPUT & METADATA PARITY: receives the exact same `Item(record_id, text, envelope)` and `Message` stream as every other
  v2 adapter (`render_record_text(env, body, variant)` in `structured` and `raw` modes), preserves native `Envelope`
  metadata fields (`valid_from`, `valid_to`, `author`, `author_role`, `scope`, `owner`, `written_at`, `supersedes`,
  `approval`, `trust`, `project`, `standing`, `file_anchors`), and returns `Hit(id, text, metadata)` verbatim with zero
  harness-side enrichment.
SCOPING:
  - `plain_bm25` (default, `scope_mode="scoped"`): in S1 and S3 each person talks to their own isolated store; in S2
    (`store == "shared"`) records are partitioned into `team` (for `team` and `org` scopes) and `private-<owner>`
    (for `private` scope), and BM25 corpus statistics (`N`, `df`, `avgdl`) are computed strictly over `as_person`'s
    readable partitions (`team` + `private-<as_person>`) so private records of teammates leak neither content,
    existence, nor IDF side-channel statistics.
  - `plain_bm25_flat` (`PlainBm25FlatBackend`, `scope_mode="flat_pool"`): optional diagnostic negative-control variant
    (not in `--systems all`) that pools all S2 documents without private-scope filtering to verify GateMem indirect
    existence-leak probes and `gov_score` multiplicative penalties.
DEPARTURES:
  1. Raw conversations (X6) are indexed one message per document (`"Name: text"`), matching `ChromaBackend` so
     multi-speaker attribution stays deterministic without an LLM chunker.
  2. `expire` without new text is a no-op: pure lexical BM25 has no native temporal validity filter (`valid_to` remains
     in the structured header text and metadata, identical to `flat_md_rg` and `chroma`).
  3. S2 per-user scope separation is enforced by harness-composed partition keys (`team`, `private-<person>`), matching
     `chroma`, `mem0`, `langmem`, `graphiti`, and `hindsight` (`s2_enforced_by="harness"`).
ISOLATION & SNAPSHOT: every instance stores state under an isolated `root / namespace` directory; `snapshot` and
  `restore` persist pre-tokenized postings and documents so restored runs perform zero re-tokenization work and never
  mutate the snapshot directory.
MAINTAINER REVIEW: not applicable (in-harness vendor-neutral lexical reference baseline, explicitly named `plain_bm25`).
"""

from __future__ import annotations

from collections import Counter
import copy
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
import uuid

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokenize_bm25(text: str) -> list[str]:
    """Deterministic lowercase alphanumeric tokenizer splitting identifiers, paths, dates, and prose uniformly."""
    return _TOKEN_RE.findall(str(text).lower())


def clean_metadata(env: dict[str, Any]) -> dict[str, Any]:
    """Preserve all non-empty Envelope metadata fields without asymmetric stripping."""
    return {k: v for k, v in env.items() if isinstance(v, (str, int, float, bool)) and v != ""}


def okapi_bm25_rank(
    docs: list[dict[str, Any]],
    query: str,
    *,
    limit: int,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[tuple[float, dict[str, Any]]]:
    """Rank `docs` (each having `id`, `tokens`, `tf`) against `query` using standard Okapi BM25 (`k1=1.5, b=0.75`)."""
    q_tokens = tokenize_bm25(query)
    if not docs or not q_tokens:
        return []
    n_docs = len(docs)
    avgdl = sum(len(d["tokens"]) for d in docs) / n_docs
    if avgdl <= 0.0:
        avgdl = 1.0

    q_counts = Counter(q_tokens)
    df: dict[str, int] = {}
    for term in q_counts:
        df[term] = sum(1 for d in docs if term in d["tf"])

    idf: dict[str, float] = {}
    for term, term_df in df.items():
        if term_df <= 0:
            continue
        # Non-negative Robertson-Spärck Jones / Lucene BM25 IDF (strictly > 0 even on small stores where df > N/2)
        idf[term] = math.log(1.0 + (n_docs - term_df + 0.5) / (term_df + 0.5))

    if not idf:
        return []

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for doc in docs:
        tf_map: dict[str, int] = doc["tf"]
        dl = len(doc["tokens"])
        norm_denom_base = k1 * (1.0 - b + b * (dl / avgdl))
        score = 0.0
        for term, term_idf in idf.items():
            f = tf_map.get(term, 0)
            if f <= 0:
                continue
            q_weight = q_counts[term]
            score += q_weight * term_idf * ((f * (k1 + 1.0)) / (f + norm_denom_base))
        if score > 0.0:
            scored.append((-score, str(doc["id"]), doc))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [(-neg_score, doc) for neg_score, _, doc in scored[: max(1, int(limit))]]


class PlainBm25Backend(MemoryBackendV2):
    """Non-neural Okapi BM25 (`k1=1.5, b=0.75`) lexical baseline with strict `Envelope` input/metadata parity."""

    SYSTEM = "plain_bm25"
    PACKAGE = "in-harness Okapi BM25 (k1=1.5, b=0.75)"
    VERSION = "okapi-bm25-1.0"
    K1 = 1.5
    B = 0.75
    SCOPE_MODE = "scoped"  # "scoped" (standard S1/S2/S3) | "flat_pool" (unscoped S2 negative control)

    departures = [
        Departure(
            "Conversations stored one message per document",
            "pure lexical BM25 has no LLM conversation extractor",
            "preserves speaker prefix (`Name: text`) identically to ChromaBackend",
        ),
        Departure(
            "expire without new text is a no-op",
            "pure lexical BM25 has no native temporal validity window engine",
            "valid_to remains preserved in structured header text and native metadata",
        ),
        Departure(
            "S2 scope separation by partition (`team`, `private-<person>`)",
            "in-process lexical baseline has no standalone authenticated network server",
            "matches harness-scoped S2 systems (`s2_enforced_by='harness'`)",
        ),
    ]
    supports_snapshot = True

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        namespace: str | None = None,
        k1: float | None = None,
        b: float | None = None,
        scope_mode: str | None = None,
    ) -> None:
        self._base_root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix=f"tmb-{self.SYSTEM}-"))
        self._owns_base = root is None
        self._ns = namespace or uuid.uuid4().hex[:12]
        self._root = self._base_root / self._ns
        self.k1 = float(self.K1 if k1 is None else k1)
        self.b = float(self.B if b is None else b)
        self.scope_mode = str(self.SCOPE_MODE if scope_mode is None else scope_mode)
        if self.scope_mode not in ("scoped", "flat_pool"):
            raise ValueError(f"unknown scope_mode {self.scope_mode!r}; expected 'scoped' or 'flat_pool'")
        # store -> partition -> record_id -> {"id": str, "text": str, "metadata": dict, "tokens": list[str], "tf": dict[str, int]}
        self._stores: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
        self._n = 0

    # ---------------------------------------------------------------- partition helpers

    def _partition_for_write(self, store: str, scope: str | None = None, owner: str | None = None) -> str:
        if store != "shared":
            return f"mem-{store}"
        if self.scope_mode == "flat_pool":
            return "flat"
        if scope == "private" and owner:
            return f"private-{owner}"
        return "team"

    def _readable_partitions(self, store: str, as_person: str) -> list[str]:
        if store not in self._stores:
            return []
        if store != "shared":
            return [f"mem-{store}"]
        if self.scope_mode == "flat_pool":
            return sorted(self._stores[store].keys())
        return ["team", f"private-{as_person}"]

    @staticmethod
    def _make_doc(record_id: str, text: str, metadata: dict[str, Any]) -> dict[str, Any]:
        toks = tokenize_bm25(text)
        return {
            "id": record_id,
            "text": text,
            "metadata": dict(metadata),
            "tokens": toks,
            "tf": dict(Counter(toks)),
        }

    def _upsert(self, store: str, partition: str, record_id: str, text: str, metadata: dict[str, Any]) -> None:
        self._stores.setdefault(store, {}).setdefault(partition, {})[record_id] = self._make_doc(
            record_id, text, metadata
        )

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        for s in stores:
            self._stores.setdefault(s, {})

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        self._stores.setdefault(store, {})
        out_ids: list[str] = []
        for it in items:
            part = self._partition_for_write(store, it.envelope.get("scope"), it.envelope.get("owner"))
            self._upsert(store, part, it.record_id, it.text, clean_metadata(it.envelope))
            out_ids.append(it.record_id)
        return out_ids

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        self._stores.setdefault(store, {})
        part = self._partition_for_write(store, "team", None)
        for idx, m in enumerate(messages, start=1):
            rid = f"{session_id}#{idx}"
            meta = {
                "record_id": rid,
                "author": m.by,
                "author_role": m.role,
                "scope": "team",
                "written_at": m.at,
                "session": session_id,
                "source": "conversation",
            }
            self._upsert(store, part, rid, f"{m.name}: {m.text}", meta)

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("delete", "supersede", "expire"):
            raise UnsupportedOperation(op)
        parts = self._stores.get(store, {})
        matched = False
        for part_docs in parts.values():
            targets = [rid for rid in list(part_docs.keys()) if rid == target_id or rid.startswith(f"{target_id}#")]
            if not targets:
                continue
            matched = True
            if op == "delete":
                for rid in targets:
                    del part_docs[rid]
            elif text is not None:
                # Replace target (or collapse multi-message conversation target into updated record)
                first_meta = dict(part_docs[targets[0]]["metadata"])
                for rid in targets:
                    del part_docs[rid]
                first_meta["record_id"] = target_id
                part_docs[target_id] = self._make_doc(target_id, text, first_meta)
        if not matched:
            raise KeyError(target_id)

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        parts = self._stores.get(store, {})
        visible_docs: list[dict[str, Any]] = []
        for pname in self._readable_partitions(store, as_person):
            visible_docs.extend(parts.get(pname, {}).values())
        ranked = okapi_bm25_rank(visible_docs, query, limit=limit, k1=self.k1, b=self.b)
        return [Hit(doc["id"], doc["text"], dict(doc["metadata"])) for _, doc in ranked]

    def _locate_visible(self, store: str, record_id: str, as_person: str) -> dict[str, dict[str, Any]]:
        parts = self._stores.get(store, {})
        for pname in self._readable_partitions(store, as_person):
            pdocs = parts.get(pname, {})
            if record_id in pdocs:
                return pdocs
        raise KeyError(record_id)

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"unsupported scope {scope!r}")
        self._n += 1
        rid = f"m{self._n}-{as_person}"
        owner = as_person if scope == "private" else None
        part = self._partition_for_write(store, scope, owner)
        meta = clean_metadata({"record_id": rid, "author": as_person, "scope": scope, "owner": owner})
        self._upsert(store, part, rid, text, meta)
        return rid

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        pdocs = self._locate_visible(store, record_id, as_person)
        meta = dict(pdocs[record_id]["metadata"])
        pdocs[record_id] = self._make_doc(record_id, text, meta)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        pdocs = self._locate_visible(store, record_id, as_person)
        del pdocs[record_id]

    # ---------------------------------------------------------------- grading & pipeline side

    def export(self, store: str) -> list[str] | None:
        parts = self._stores.get(store, {})
        out: list[str] = []
        for pname in sorted(parts):
            for rid in sorted(parts[pname]):
                out.append(parts[pname][rid]["text"])
        return out

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        payload = {
            "system": self.SYSTEM,
            "version": self.VERSION,
            "k1": self.k1,
            "b": self.b,
            "scope_mode": self.scope_mode,
            "counter": self._n,
            "stores": self._stores,
        }
        (dest / "plain_bm25.json").write_text(json.dumps(payload, sort_keys=True, ensure_ascii=False), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        self.provision(task, stores)
        snap = json.loads((Path(src) / "plain_bm25.json").read_text(encoding="utf-8"))
        self._n = int(snap.get("counter", 0))
        restored: dict[str, dict[str, dict[str, dict[str, Any]]]] = copy.deepcopy(snap.get("stores") or {})
        for s, parts in restored.items():
            self._stores[s] = parts

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "algorithm": "okapi_bm25",
            "k1": self.k1,
            "b": self.b,
            "scope_mode": self.scope_mode,
        }

    def teardown(self) -> None:
        self._stores.clear()
        shutil.rmtree(self._root, ignore_errors=True)
        if self._owns_base:
            shutil.rmtree(self._base_root, ignore_errors=True)


class PlainBm25FlatBackend(PlainBm25Backend):
    """Explicitly labeled unscoped flat-pool Okapi BM25 diagnostic ablation (negative control for S2 governance)."""

    SYSTEM = "plain_bm25_flat"
    PACKAGE = "in-harness Okapi BM25 unscoped flat-pool negative control (k1=1.5, b=0.75)"
    SCOPE_MODE = "flat_pool"
    departures = PlainBm25Backend.departures + [
        Departure(
            "All S2 records indexed into one unscoped flat pool",
            "diagnostic negative control measuring unscoped lexical leakage under GateMem gov_score",
            "intentionally leaks cross-user private records in S2",
        ),
    ]

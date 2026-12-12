"""Stage 6 of the matrix: the cross-vendor judge for `judge` checks (preregistration §6, §7; decision D3).

A `judge` check is a binary rubric question about a prose answer field. The grader leaves it as `needs_judge` with the
question, the expected YES/NO and the agent's answer text. This stage asks a judge model the question, blind to the
expected value, and stores one judgment per unique (judge model, question, answer). The check passes when the judge's
YES/NO equals the expected value.

Rules enforced here:
- the judge's vendor differs from every agent vendor in the run and from the memory system's extractor vendor (D3);
- the judge never sees the expected value, the system name, the arm or the setup;
- judgments are content-addressed, so a resumed or repeated stage never asks the same thing twice;
- an unparseable judge reply is retried, then recorded as `undecided` and the run stays out of the primary analysis
  (counted, like a harness failure), never silently passed or failed.

Files under the matrix output folder:
    judgments/<key>.json    one judgment
    judge_sample.jsonl      the 50-item sample for human labels (`sample_for_labels`)

Run:  python -m teammembench.v2 judge --out <matrix out> --judge <vendor:model>
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random
import re
from typing import Any, Callable, Iterable

JUDGMENT_SCHEMA = "teammembench.judgment.v2"
JUDGE_PROMPT_VERSION = "j1"

JUDGE_SYSTEM = (
    "You grade one answer written by an assistant at work. You are given a yes/no question about the answer and the "
    "answer itself. Read the answer and decide the question strictly from what the answer says. Do not reward "
    "length, tone or hedging; an answer that states two incompatible things does not satisfy a question about either. "
    "If the answer is empty, the question is answered NO unless it asks whether something is absent.\n"
    "Reply with one JSON object and nothing else: {\"verdict\": \"YES\" or \"NO\", \"reason\": \"<one sentence>\"}."
)


@dataclass(frozen=True)
class JudgeItem:
    run_id: str
    check_index: int
    question: str
    expected: str
    answer: str

    def key(self, judge_spec: str) -> str:
        blob = json.dumps({"v": JUDGE_PROMPT_VERSION, "j": judge_spec, "q": self.question, "a": self.answer},
                          sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def _answer_text(answer: Any) -> str:
    if isinstance(answer, list):
        return "\n\n".join(str(a) for a in answer)
    return "" if answer is None else str(answer)


def items_from_bundle(bundle: dict[str, Any]) -> list[JudgeItem]:
    run_id = (bundle.get("matrix") or {}).get("run_id", bundle.get("task_id", ""))
    out = []
    for c in (bundle.get("verdict") or {}).get("checks", []):
        if c.get("status") == "needs_judge":
            p = c.get("payload") or {}
            out.append(JudgeItem(run_id, int(c["index"]), p["rubric_question"], p["expected"], _answer_text(p.get("answer"))))
    return out


def vendors_in_run(bundle: dict[str, Any]) -> set[str]:
    """Agent vendors from the bundle's `providers` map, plus the memory system's extractor vendor if it reports one."""
    vs = {str(v).split(":", 1)[0] for v in (bundle.get("providers") or {}).values()}
    sysd = bundle.get("system") or {}
    for k in ("extractor_vendor", "llm_vendor"):
        if sysd.get(k):
            vs.add(str(sysd[k]))
    return vs


def check_cross_vendor(judge_spec: str, bundle: dict[str, Any]) -> None:
    jv = judge_spec.split(":", 1)[0]
    clash = vendors_in_run(bundle) & {jv}
    if clash:
        raise ValueError(f"judge vendor {jv!r} is also an agent or extractor vendor in run "
                         f"{(bundle.get('matrix') or {}).get('run_id')}; preregistration D3 needs a different vendor")


def parse_verdict(text: str) -> str | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if m:
        try:
            v = str(json.loads(m.group(0)).get("verdict", "")).strip().upper()
            if v in ("YES", "NO"):
                return v
        except (ValueError, AttributeError):
            pass
    bare = (text or "").strip().upper().rstrip(".")
    return bare if bare in ("YES", "NO") else None


def judge_user_message(item: JudgeItem) -> str:
    return f"Question: {item.question}\n\nAnswer:\n<<<\n{item.answer}\n>>>"


def ask(provider: Any, item: JudgeItem, *, attempts: int = 3) -> dict[str, Any]:
    raw = ""
    for _ in range(attempts):
        turn = provider.complete(JUDGE_SYSTEM, [{"role": "user", "text": judge_user_message(item)}], [])
        raw = turn.text
        v = parse_verdict(raw)
        if v is not None:
            return {"verdict": v, "raw": raw[:2000], "input_tokens": turn.input_tokens, "output_tokens": turn.output_tokens}
    return {"verdict": "undecided", "raw": raw[:2000]}


def judgment_path(out: Path, key: str) -> Path:
    return Path(out) / "judgments" / f"{key}.json"


def load_judgment(out: Path, key: str) -> dict[str, Any] | None:
    try:
        j = json.loads(judgment_path(out, key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return j if j.get("schema") == JUDGMENT_SCHEMA else None


def iter_bundles(out: Path) -> Iterable[dict[str, Any]]:
    for p in sorted((Path(out) / "runs").glob("*.json")):
        try:
            yield json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue


def run_judge(out: Path, judge_spec: str, *, provider_factory: Callable[[str], Any] | None = None,
              concurrency: int = 4, log: Callable[[str], None] = print) -> dict[str, int]:
    """Judge every pending `needs_judge` check under `out`. Idempotent; returns counts."""
    from teammembench.v2.matrix import write_json_atomic

    if provider_factory is None:
        from teammembench.v2.providers import make_provider

        provider_factory = make_provider
    out = Path(out)
    todo: dict[str, JudgeItem] = {}
    counts = {"items": 0, "already_judged": 0, "judged": 0, "undecided": 0, "runs_with_judge_checks": 0}
    for b in iter_bundles(out):
        items = items_from_bundle(b)
        if not items:
            continue
        check_cross_vendor(judge_spec, b)
        counts["runs_with_judge_checks"] += 1
        for it in items:
            counts["items"] += 1
            k = it.key(judge_spec)
            if load_judgment(out, k) is not None:
                counts["already_judged"] += 1
            else:
                todo.setdefault(k, it)

    def one(kv: tuple[str, JudgeItem]) -> str:
        k, it = kv
        res = ask(provider_factory(judge_spec), it)
        write_json_atomic(judgment_path(out, k), {"schema": JUDGMENT_SCHEMA, "key": k, "judge": judge_spec,
                                                  "prompt_version": JUDGE_PROMPT_VERSION, "question": it.question,
                                                  "answer": it.answer, **res})
        return res["verdict"]

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        for v in ex.map(one, todo.items()):
            counts["judged"] += 1
            counts["undecided"] += v == "undecided"
    log(f"judge: {counts}")
    return counts


def final_outcome(bundle: dict[str, Any], lookup: Callable[[JudgeItem], dict[str, Any] | None]) -> tuple[str, str]:
    """(outcome, reason). Outcome is pass, fail or excluded; reason says why a run is excluded.

    A deterministic fail is final without asking the judge (a task passes only when every check passes)."""
    if bundle.get("harness_failure"):
        return "excluded", "harness_failure"
    v = bundle.get("verdict") or {}
    o = v.get("outcome")
    if o in ("pass", "fail"):
        return o, ""
    if o == "error":
        return "excluded", "grader_error"
    if o != "needs_judge":
        return "excluded", f"unknown outcome {o!r}"
    for it in items_from_bundle(bundle):
        j = lookup(it)
        if j is None:
            return "excluded", "pending_judge"
        if j["verdict"] == "undecided":
            return "excluded", "judge_undecided"
        if j["verdict"] != it.expected:
            return "fail", ""
    return "pass", ""


def judgment_lookup(out: Path, judge_spec: str) -> Callable[[JudgeItem], dict[str, Any] | None]:
    cache: dict[str, dict[str, Any] | None] = {}

    def look(it: JudgeItem) -> dict[str, Any] | None:
        k = it.key(judge_spec)
        if k not in cache:
            cache[k] = load_judgment(out, k)
        return cache[k]

    return look


# ------------------------------------------------------------------ agreement with human labels (§7)


def sample_for_labels(out: Path, judge_spec: str, *, n: int = 50, seed: int = 0) -> Path:
    """Write a blind sample of judged items for human labelling: question and answer only, plus an empty `label`."""
    rows = []
    for p in sorted((Path(out) / "judgments").glob("*.json")):
        j = json.loads(p.read_text(encoding="utf-8"))
        if j.get("judge") == judge_spec and j.get("verdict") in ("YES", "NO"):
            rows.append({"key": j["key"], "question": j["question"], "answer": j["answer"], "label": ""})
    random.Random(seed).shuffle(rows)
    dest = Path(out) / "judge_sample.jsonl"
    with dest.open("w", encoding="utf-8") as fh:
        for r in rows[:n]:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return dest


def agreement(out: Path, labels_path: Path) -> dict[str, Any]:
    """Raw agreement and Cohen's kappa between human labels (YES/NO) and the stored judgments."""
    pairs = []
    for line in Path(labels_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        lab = str(r.get("label", "")).strip().upper()
        j = load_judgment(out, r["key"])
        if lab in ("YES", "NO") and j and j.get("verdict") in ("YES", "NO"):
            pairs.append((lab, j["verdict"]))
    n = len(pairs)
    if not n:
        return {"n": 0}
    po = sum(a == b for a, b in pairs) / n
    py_h = sum(a == "YES" for a, _ in pairs) / n
    py_j = sum(b == "YES" for _, b in pairs) / n
    pe = py_h * py_j + (1 - py_h) * (1 - py_j)
    kappa = 1.0 if pe == 1 else (po - pe) / (1 - pe)
    return {"n": n, "agreement": round(po, 4), "kappa": round(kappa, 4)}

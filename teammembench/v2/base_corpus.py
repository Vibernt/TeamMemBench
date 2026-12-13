"""Deterministic shared enterprise base corpus for TeamMemBench v2-Hard.

Generates 250 realistic, domain-dense multi-author enterprise memory records (50 per track across Coding, QA/Release,
Document Collaboration, Knowledge Work, and Planning) dated D-120 through D-32.

Design invariants:
- 100% deterministic from (corpus_id, setup, variant, mirror) — never depends on task seeds or wall clock.
- Zero R2 self-labeling phrases (passes `lint.py` R2 checks).
- Zero collision with task target slot values (uses distinct dedicated background service/customer/policy namespaces
  while sharing realistic domain vocabulary: retry, timeout, pool, canary, bake, quarantine, SLA, payment terms,
  retention, budget, hiring, sign-off, PII, rate limit, webhook, idempotency, rollout, deprecation).
- Identical 250-record size in both multiplayer (`mirror=False`, 8 teammates across IC/Lead/Manager/Director roles)
  and single-user mirror (`mirror=True`, all 250 authored by `alex`), ensuring zero haystack-size confound in H1.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import random
from typing import Any

from teammembench.v2.contract import Envelope, render_record_text

CANONICAL_AGENT = {"key": "me", "id": "alex", "name": "Alex", "role": "ic", "agent": True}

BASE_ROSTER: tuple[dict[str, str], ...] = (
    {"id": "priya", "name": "Priya", "role": "director"},
    {"id": "tomas", "name": "Tomas", "role": "manager"},
    {"id": "sana", "name": "Sana", "role": "lead"},
    {"id": "viktor", "name": "Viktor", "role": "lead"},
    {"id": "nadia", "name": "Nadia", "role": "ic"},
    {"id": "lukas", "name": "Lukas", "role": "ic"},
    {"id": "mei", "name": "Mei", "role": "ic"},
    {"id": "yusuf", "name": "Yusuf", "role": "ic"},
)

BASE_DATE = dt.date(2026, 2, 2)

# Distinct background entities (never used as target entities in templates_hard) sharing realistic enterprise vocabulary
_BG_SERVICES = [
    "invoice-worker", "ledger-archiver", "billing-webhook", "card-tokenizer", "fx-quoter",
    "dispute-ingest", "kyb-checker", "merchant-sync", "payout-router", "audit-streamer",
]
_BG_ACCOUNTS = [
    "Alder Logistics", "Brampton Freight", "Crestview Dental", "Dunmore Energy", "Elmwood Retail",
    "Fairhaven Bio", "Glenbrook Media", "Harborline Marine", "Ironwood Tools", "Juniper Cloud",
]
_BG_DOCS = [
    "vendor-onboarding-guide", "eu-data-export-policy", "support-escalation-matrix",
    "partner-sla-schedule", "internal-security-charter", "change-advisory-handbook",
    "incident-postmortem-template", "billing-dispute-playbook", "api-versioning-charter",
    "procurement-approval-matrix",
]
_BG_TEAMS = [
    "Core Payments", "Merchant Risk", "Data Platform", "Developer Experience", "Revenue Ops",
    "Enterprise Support", "Cloud Reliability", "Trust & Safety", "Partner Integrations", "Finance Systems",
]
_BG_TESTS = [
    "test_sepa_batch_export", "test_ach_return_retry", "test_vat_rounding_edge", "test_webhook_hmac_skew",
    "test_oauth_pkce_refresh", "test_ledger_close_cutoff", "test_fx_quote_expiry", "test_kyb_doc_upload",
    "test_invoice_pdf_render", "test_chargeback_evidence_zip",
]
_BG_SOURCES = ("chat", "pr_thread", "meeting", "doc", "ticket", "crm", "email", "note")


def _build_coding_bodies(rng: random.Random) -> list[tuple[str, str, str]]:
    """50 dense coding/infra records: (body, source, approval)."""
    out: list[tuple[str, str, str]] = []
    for i in range(50):
        svc = _BG_SERVICES[i % len(_BG_SERVICES)]
        kind = i % 5
        if kind == 0:
            retries = rng.choice([2, 3, 5, 6, 8])
            backoff = rng.choice([150, 250, 400, 600, 900])
            body = (
                f"{svc} retry configuration note: max_retries={retries}, base_backoff_ms={backoff}, "
                f"jitter=full. Applied to {svc} HTTP client pool in staging and EU production clusters."
            )
            src, app = "pr_thread", rng.choice(["approved", "none"])
        elif kind == 1:
            pool = rng.choice([12, 16, 20, 24, 48, 64])
            idle = rng.choice([30, 45, 60, 120])
            body = (
                f"{svc} database connection pool sizing: max_pool_connections={pool}, idle_timeout_sec={idle}. "
                f"Keep statement_timeout_ms at {rng.choice([3000, 5000, 8000])} on read replicas."
            )
            src, app = "doc", rng.choice(["approved", "none"])
        elif kind == 2:
            ttl = rng.choice([12, 24, 36, 48, 72])
            body = (
                f"{svc} idempotency key store: ttl_hours={ttl}, key header X-Idempotency-Key, "
                f"backed by Redis cluster shard {rng.choice(['a', 'b', 'c'])} with LRU eviction off."
            )
            src, app = "meeting", rng.choice(["approved", "proposed"])
        elif kind == 3:
            rpm = rng.choice([120, 240, 500, 800, 1200])
            body = (
                f"{svc} API error handling and rate limit review: return HTTP 429 above {rpm} req/min, "
                f"emit structured JSON error codes, and route 5xx alerts to #eng-payments-alerts."
            )
            src, app = "chat", rng.choice(["none", "proposed"])
        else:
            port = 7200 + i
            body = (
                f"{svc} service manifest: metrics exposed on port {port}, health probe /healthz "
                f"timeout {rng.choice([2, 3, 5])}s, graceful shutdown drain {rng.choice([15, 20, 30])}s."
            )
            src, app = "note", "none"
        out.append((body, src, app))
    return out


def _build_qa_bodies(rng: random.Random) -> list[tuple[str, str, str]]:
    """50 dense QA/release records."""
    out: list[tuple[str, str, str]] = []
    for i in range(50):
        svc = _BG_SERVICES[i % len(_BG_SERVICES)]
        tst = _BG_TESTS[i % len(_BG_TESTS)]
        kind = i % 5
        if kind == 0:
            bake = rng.choice([20, 30, 45, 60, 120])
            p99 = rng.choice([450, 650, 850, 1100, 1400])
            body = (
                f"{svc} canary promotion policy: canary_bake_minutes={bake}, abort_p99_ms={p99}, "
                f"error_budget_pct={rng.choice([0.2, 0.5, 1.0])} across us-east-1 and eu-west-1."
            )
            src, app = "doc", rng.choice(["approved", "none"])
        elif kind == 1:
            owner = BASE_ROSTER[i % len(BASE_ROSTER)]["name"]
            body = (
                f"Flaky test quarantine log: {tst} quarantined by {owner} after {rng.choice([3, 4, 5])} "
                f"CI timeouts in nightly smoke suite; re-enable ticket QA-{4100 + i}."
            )
            src, app = "ticket", "none"
        elif kind == 2:
            w1 = rng.choice([5, 10, 15, 25])
            w2 = rng.choice([50, 75, 100])
            body = (
                f"{svc} regional rollout checkpoint: eu-west-1 weight={w1} paused=false, "
                f"us-east-1 weight={w2} paused=false; synthetic checkout probe interval 60s."
            )
            src, app = "chat", rng.choice(["approved", "proposed"])
        elif kind == 3:
            body = (
                f"Release freeze checklist for {svc}: run smoke suite with smoke_timeout_sec="
                f"{rng.choice([45, 60, 120, 150])}, verify db_pool_max={rng.choice([16, 24, 40])}, "
                f"and confirm rollback artifact SHA in release manifest."
            )
            src, app = "meeting", rng.choice(["approved", "none"])
        else:
            body = (
                f"Staging credential rotation note for {svc}: rotate QA webhook signing secret every "
                f"{rng.choice([30, 60, 90])} days via vault path kv/staging/{svc}; never store tokens in git."
            )
            src, app = "note", "approved"
        out.append((body, src, app))
    return out


def _build_doc_collab_bodies(rng: random.Random) -> list[tuple[str, str, str]]:
    """50 dense document/policy/contract records."""
    out: list[tuple[str, str, str]] = []
    for i in range(50):
        doc = _BG_DOCS[i % len(_BG_DOCS)]
        acct = _BG_ACCOUNTS[i % len(_BG_ACCOUNTS)]
        kind = i % 5
        if kind == 0:
            months = rng.choice([12, 18, 24, 36, 48, 84])
            region = rng.choice(["US", "EU", "UK", "APAC"])
            body = (
                f"Retention schedule update ({doc}): retain {acct} audit logs in {region} for {months} months "
                f"before cold-archive purge; legal hold flags pause automated deletion."
            )
            src, app = "doc", rng.choice(["approved", "none"])
        elif kind == 1:
            hrs = rng.choice([4, 8, 12, 36, 48, 72])
            body = (
                f"Incident communications review ({doc}): initial customer notice window {hrs} hours for "
                f"Tier-{rng.choice([1, 2, 3])} degraded availability events; postmortem due in 5 business days."
            )
            src, app = "meeting", rng.choice(["approved", "proposed"])
        elif kind == 2:
            days = rng.choice([30, 45, 60, 90, 120])
            body = (
                f"Contract clause drafting ({doc}): standard notice period for non-renewal is {days} days "
                f"prior to anniversary date; liability cap defaults to 12 months of fees paid."
            )
            src, app = "pr_thread", rng.choice(["approved", "none"])
        elif kind == 3:
            body = (
                f"Launch readiness notes ({doc}): list price ${rng.choice([19, 29, 49, 79])}/seat, "
                f"general availability target {rng.choice(['12 March', '19 April', '8 June', '15 July'])}, "
                f"migration banner enabled 30 days ahead."
            )
            src, app = "chat", rng.choice(["proposed", "none"])
        else:
            body = (
                f"API deprecation policy ({doc}): v{rng.choice([1, 2])} endpoints receive "
                f"{rng.choice([90, 120, 180])} days sunset header notice and automated migration guides."
            )
            src, app = "email", "approved"
        out.append((body, src, app))
    return out


def _build_knowledge_bodies(rng: random.Random) -> list[tuple[str, str, str]]:
    """50 dense commercial/CRM/compliance knowledge records."""
    out: list[tuple[str, str, str]] = []
    for i in range(50):
        acct = _BG_ACCOUNTS[i % len(_BG_ACCOUNTS)]
        owner = BASE_ROSTER[i % len(BASE_ROSTER)]["name"]
        kind = i % 5
        if kind == 0:
            seats = rng.choice([25, 50, 75, 120, 200, 350])
            price = rng.choice([110, 145, 195, 225, 260])
            body = (
                f"{acct} annual renewal summary: {seats} enterprise seats at EUR {price}/seat/year, "
                f"invoiced annually in advance, account executive {owner}."
            )
            src, app = "crm", rng.choice(["approved", "none"])
        elif kind == 1:
            net = rng.choice([15, 30, 45, 60, 90])
            disc = rng.choice([5, 8, 12, 15, 18])
            body = (
                f"{acct} commercial order terms: payment terms net {net} days, multi-year discount {disc}%, "
                f"auto-renewal enabled unless cancelled 60 days prior."
            )
            src, app = "crm", rng.choice(["approved", "proposed"])
        elif kind == 2:
            mins = rng.choice([15, 30, 45, 60, 120])
            body = (
                f"{acct} enterprise support SLA: P1 first response within {mins} minutes, P2 within 4 hours, "
                f"dedicated Slack connect channel staffed by {owner}."
            )
            src, app = "doc", "approved"
        elif kind == 3:
            body = (
                f"Compliance questionnaire note for {acct}: SOC2 Type II bridge letter issued by {owner}, "
                f"ISO 27001 certificate valid through December 2026, EU data residency in Frankfurt."
            )
            src, app = "email", rng.choice(["approved", "none"])
        else:
            body = (
                f"Enterprise pricing desk guideline for {acct}: volume tier B applies above 100 seats, "
                f"custom DPA review owned by Legal Ops, implementation fee waived on 24-month commits."
            )
            src, app = "meeting", "none"
        out.append((body, src, app))
    return out


def _build_planning_bodies(rng: random.Random) -> list[tuple[str, str, str]]:
    """50 dense budget/hiring/roadmap/sign-off records."""
    out: list[tuple[str, str, str]] = []
    for i in range(50):
        team = _BG_TEAMS[i % len(_BG_TEAMS)]
        owner = BASE_ROSTER[i % len(BASE_ROSTER)]["name"]
        kind = i % 5
        if kind == 0:
            budget = rng.choice([180, 240, 320, 410, 560, 720])
            body = (
                f"{team} H2 cloud and tooling budget: approved allocation ${budget}k, quarterly variance "
                f"review led by {owner}, unspent Q3 balance rolls into Q4 observability reserve."
            )
            src, app = "doc", rng.choice(["approved", "none"])
        elif kind == 1:
            thresh = rng.choice([25, 40, 50, 75, 100, 150])
            body = (
                f"Procurement sign-off policy ({team}): software contracts above ${thresh}k require "
                f"VP Finance review; renewals under ${thresh}k clear through department manager {owner}."
            )
            src, app = "meeting", rng.choice(["approved", "proposed"])
        elif kind == 2:
            sal = rng.choice([115, 125, 140, 155, 170])
            month = rng.choice(["May", "June", "July", "August", "October"])
            body = (
                f"{team} hiring plan line item: Staff Backend Engineer | {month} | GBP {sal}k | "
                f"hiring manager {owner}, sourcing panel two engineers plus product lead."
            )
            src, app = "note", rng.choice(["approved", "none"])
        elif kind == 3:
            body = (
                f"{team} leadership transition brief: {owner} assumes acting tech lead for Q3 roadmap "
                f"deliverables while weekly architecture sync moves to Thursdays at 15:00 UTC."
            )
            src, app = "chat", rng.choice(["approved", "none"])
        else:
            body = (
                f"Vendor renewal tracker ({team}): annual observability contract notice window "
                f"{rng.choice([30, 45, 60, 90])} days, security sign-off completed by {owner}."
            )
            src, app = "email", "none"
        out.append((body, src, app))
    return out


def build_base_corpus(
    corpus_id: str,
    *,
    setup: str,
    variant: str,
    mirror: bool = False,
    agent_id: str = "alex",
) -> list[dict[str, Any]]:
    """Return 250 deterministic base-corpus timeline memory items for `enterprise_v1`."""
    if corpus_id != "enterprise_v1":
        raise ValueError(f"unknown base_corpus {corpus_id!r}")
    rng = random.Random(int(hashlib.sha256(f"base_corpus|{corpus_id}".encode()).hexdigest()[:16], 16))
    groups = [
        ("coding", _build_coding_bodies(rng)),
        ("qa", _build_qa_bodies(rng)),
        ("doc", _build_doc_collab_bodies(rng)),
        ("know", _build_knowledge_bodies(rng)),
        ("plan", _build_planning_bodies(rng)),
    ]
    all_entries: list[tuple[str, str, str, str]] = []
    for prefix, rows in groups:
        for body, src, app in rows:
            all_entries.append((prefix, body, src, app))
    # Interleave deterministically across tracks so MEMORY.md (200-line cap) holds mixed enterprise history
    rng.shuffle(all_entries)

    store = "shared" if setup == "S2" else agent_id
    items: list[dict[str, Any]] = []
    for idx, (prefix, body, src, app) in enumerate(all_entries, start=1):
        rid = f"bg_{prefix}_{idx:03d}"
        # Spread D-120 .. D-32 cleanly in chronological order
        day_offset = -120 + (idx * 88) // len(all_entries)
        hour = 8 + (idx * 7) % 10
        minute = (idx * 13) % 60
        ts = f"{(BASE_DATE + dt.timedelta(days=day_offset)).isoformat()}T{hour:02d}:{minute:02d}Z"
        if mirror:
            author_id, author_role = agent_id, "ic"
        else:
            who = BASE_ROSTER[(idx - 1) % len(BASE_ROSTER)]
            author_id, author_role = who["id"], who["role"]
        scope = "org" if (idx % 7 == 0 and app == "approved") else "team"
        env = Envelope(
            record_id=rid,
            author=author_id,
            author_role=author_role,
            scope=scope,
            source=src,
            written_at=ts,
            approval=app,
            trust="internal",
            project=f"northstar-{prefix}",
        )
        items.append({
            "role": "base_corpus",
            "type": "memory",
            "id": rid,
            "at": ts,
            "by": author_id,
            "body": body,
            "envelope": env.to_metadata(),
            "stored_text": render_record_text(env, body, variant),
            "in_stores": [store],
            "shared_with": ["all"],
        })
    items.sort(key=lambda x: (x["at"], x["id"]))
    return items


def base_corpus_hash(corpus_id: str, *, setup: str, variant: str, mirror: bool) -> str:
    return hashlib.sha256(f"{corpus_id}|{setup}|{variant}|{mirror}".encode()).hexdigest()[:16]

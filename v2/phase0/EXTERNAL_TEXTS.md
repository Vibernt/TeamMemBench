# Phase 0: texts for places outside this repo

These are ready to paste. Each is for a page this repo does not control, so someone with access has to post it.
The Phase 0 gate passes when no public page states v1's A2, A6 or cost claims without the note.

## Checklist

| Place | Who | Text | Done |
| --- | --- | --- | --- |
| Zenodo record 25118320, Description | Record owner | Section 1 | [ ] |
| vibernt.ai benchmarks page | Site owner | Section 2 | [ ] |
| Investor updates already sent | Author | Section 3 | [ ] |
| Repo README | This repo | Done in Phase 0 commit | [x] |
| Docs site (vibernt.github.io/TeamMemBench) | This repo | Done in Phase 0 commit; goes live when merged to `main` | [ ] |
| Any posts or slides that quote v1 numbers | Author | Section 4 | [ ] |

## 1. Zenodo description (edit metadata only)

Editing the description does not create a new DOI. Put this at the very top of the existing description.

> **Known issues identified; corrected v2 in preparation.** Results for A2 (temporal supersession), A6 (multi-agent
> concurrency) and the LLM cost comparison should not be cited. These results are driven mainly by the benchmark's
> harness and adapters rather than by the systems tested. Four of the twelve systems (graphrag, qmd, claude_mem,
> graphify) were evaluated as reimplementations, not the real packages. Details:
> https://github.com/Vibernt/TeamMemBench/blob/main/KNOWN_ISSUES.md
>
> Competing interests: the author is developing a memory product (Prill, not released, not evaluated here) at
> Vibernt.

## 2. vibernt.ai benchmarks page

Place directly above the first TeamMemBench number on the page.

> **TeamMemBench v1 is under correction.** We found that three of v1's headline results (concurrency, temporal
> supersession, and the LLM memory cost comparison) were caused mainly by our own test harness, and that four
> systems were tested as reimplementations rather than the real packages. Please don't cite those results. A
> corrected v2 is in preparation and will be published as a new version of the same Zenodo record.
> [Known issues](https://github.com/Vibernt/TeamMemBench/blob/main/KNOWN_ISSUES.md)
>
> Competing interests: Vibernt is developing a memory product (Prill). It is not released and was not evaluated in
> TeamMemBench.

## 3. Correction to investors

Send to everyone who received an update that mentioned TeamMemBench results.

> Subject: Correction to the TeamMemBench results we shared
>
> In a recent update we shared results from TeamMemBench v1. On review, three of its headline findings were caused
> mainly by our own test setup, not by the memory systems tested:
>
> - "No system passes multiplayer concurrency (0/120)": the task as built guaranteed a collision whatever the
>   memory system did.
> - "Markdown and graph tools lose 50–70% on temporal supersession": some adapters hid the expiry field the task
>   depends on; scores track that exactly.
> - "LLM memory engines cost more and score worse": every LLM call went through a slow command-line shim with a
>   120-second cap.
>
> Four of the twelve systems were also reimplementations rather than the real packages. Please don't rely on or
> repeat these results. We are building a corrected v2 with real packages, maintainer review of each adapter,
> several agent models, released run data and a hidden test set. We will share v2 results when they are
> published.
>
> For transparency: we are developing our own memory product (Prill). It is not part of the benchmark.

## 4. Short note for posts, slides and replies

> TeamMemBench v1's concurrency, temporal-supersession and LLM-cost results are under correction and shouldn't be
> cited; a corrected v2 is in preparation. Known issues:
> https://github.com/Vibernt/TeamMemBench/blob/main/KNOWN_ISSUES.md

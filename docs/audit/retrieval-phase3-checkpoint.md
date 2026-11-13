# Retrieval reliability checkpoint through Phase 3.3B

Date: 2026-11-13. Branch: `dev_az`. Commit message: `refactor: stabilize literature retrieval through phase 3.3B`.

Parent commit: `947278d4fbd3e1ef3a45612b012f10185a76ec61`. This report is included in the checkpoint; the resulting commit SHA is reported separately after creation.

## Scope and isolation

The checkpoint contains 11 implementation files, eight retrieval test files and nine retrieval audit documents (including this report). Existing dependencies suffice; the optional OpenAI configuration and lockfile changes are unrelated and excluded. All changes were isolated at file level; no partial hunks, implementation edits, resets, stashes or discards were needed.

| Milestone | Included behavior |
| --- | --- |
| 3.2A | Bounded provider/route acquisition counts, supplying-route attribution and source-health reporting. |
| 3.2B | PubMed inclusive UTC calendar acquisition bounds with the existing exact publication-window gate. |
| 3.2C | Bounded PubMed search/fetch batches, stable PMID order, partial-result retention and truncation reporting. |
| 3.2D | Query/window/limit compatibility signatures, safe cache migration and stale rules, bounded retries and transport status diagnostics. |
| 3.3A | ChemRxiv route provenance, explicit identifiers/versions, HTML text normalization and abstract-fallback flags. |
| 3.3B | Up to four 50-item Crossref pages within the overall 200-position budget, identifier duplicate detection, earlier-page retention and separate cap/failure diagnostics. |

## Offline verification

The exact Git index was exported to a separate temporary directory and tested without excluded working-tree implementation files. Project imports were checked after testing: none leaked from the original workspace into that export. The complete working-tree suite was also rerun. The final addition after export is this non-executable audit document; all tested source/test/configuration blobs remain identical.

Network guards block socket connect, connect_ex, sendto, create_connection and getaddrinfo. The guard is loaded through sitecustomize and inherited by Python subprocesses. Runs use HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1 and PYTHONHASHSEED=0; provider/generation interactions are mocked. No live provider requests, paid calls or production publication run occurred.

| Run | Result | Runner wall time | Network attempts | Project import leaks |
| --- | --- | --- | --- | --- |
| staged-focused | 329 passed | 37.78 s | 0 | 0 |
| staged-full | 667 passed | 190.05 s | 0 | 0 |
| working-full | 950 passed | 214.58 s | 0 | 0 |

The isolated suite intentionally excludes unrelated uncommitted test additions and uses the committed versions of unrelated modified tests. Its smaller count is therefore expected. The larger working-tree run additionally verifies that retrieval changes coexist with the preserved unrelated work.

Focused Crossref tests specifically cover the unchanged overall cap, bounded requests/offsets, recovery after later HTTP/parse failures, cap truncation versus acquisition failure, RSS -> Crossref -> Cambridge fallback, explicit versions and per-record provenance.

## Review and preservation checks

- The complete tracked diff and all changed/untracked files were inventoried and classified. Required project imports exist in the isolated checkpoint; excluded source/configuration changes are unnecessary for retrieval tests.
- Staged source/tests compile; Git whitespace checks pass. No generated publication/data outputs, PDFs, environment files, credentials or local caches are staged.
- High-confidence private-key/provider-token checks across all 115 original changed/untracked files found no matches. Four credential-URL pattern matches in selected tests are controlled sanitization fixtures; they contain no actual credentials.
- No active Git hooks or configured commit signing were found. No push or remote command is part of this checkpoint.
- SHA-256 checks confirm all 115 original changed/untracked file contents are unchanged by checkpoint preparation. The report is the only newly created repository file in this task.

## Included files

All paths below are committed as one retrieval checkpoint:

- `docs/audit/retrieval-phase3-cache-transport.md`
- `docs/audit/retrieval-phase3-checkpoint.md`
- `docs/audit/retrieval-phase3-chemrxiv-pagination.md`
- `docs/audit/retrieval-phase3-chemrxiv-provenance.md`
- `docs/audit/retrieval-phase3-diagnosis.md`
- `docs/audit/retrieval-phase3-findings.json`
- `docs/audit/retrieval-phase3-observability.md`
- `docs/audit/retrieval-phase3-pubmed-date-bounds.md`
- `docs/audit/retrieval-phase3-pubmed-pagination.md`
- `src/digest_core/cache.py`
- `src/run_pipeline.py`
- `src/sources/acquisition.py`
- `src/sources/cache_policy.py`
- `src/sources/chemrxiv.py`
- `src/sources/chemrxiv_metadata.py`
- `src/sources/crossref_pagination.py`
- `src/sources/outcomes.py`
- `src/sources/pubmed.py`
- `src/sources/pubmed_acquisition.py`
- `src/sources/retrieval.py`
- `tests/test_acquisition_observability.py`
- `tests/test_cache_transport.py`
- `tests/test_chemrxiv_provenance.py`
- `tests/test_crossref_pagination.py`
- `tests/test_pubmed_date_bounds.py`
- `tests/test_pubmed_pagination.py`
- `tests/test_retrieval_cache.py`
- `tests/test_source_health_and_dates.py`

## Intentionally excluded files

The following 88 original changed/untracked files remain in the working tree. They cover scientific evaluation/coverage, summarization/citations, experimental workflows, optional OpenAI configuration, general refactoring notes, generated outputs, PDFs and local task state. Nothing was discarded or overwritten.

- `.fulltext-eval-work.json`
- `.fulltext-preservation-check.json`
- `AGENTS.md`
- `README.md`
- `data/clustered_papers.json`
- `data/filtered_papers.json`
- `data/paper_archive.json`
- `data/paper_sentences.json`
- `data/pdfs/2611.04121v1.pdf`
- `data/pdfs/2611.06237v1.pdf`
- `data/pdfs/2611.07125v1.pdf`
- `data/pdfs/2611.08420v1.pdf`
- `data/raw_papers.json`
- `data/summaries.json`
- `docs/architecture.md`
- `docs/archive.html`
- `docs/audit/baseline-results.json`
- `docs/audit/baseline.py`
- `docs/audit/kolta-cardinal-normalization-fix.md`
- `docs/audit/kolta-citation-rendering-stage2.md`
- `docs/audit/kolta-final-acceptance-preflight.md`
- `docs/audit/kolta-one-pair-results-2026-11-10.json`
- `docs/audit/kolta-one-pair-results-2026-11-10.md`
- `docs/audit/kolta-openai-validation-diagnostic.md`
- `docs/audit/kolta-scientific-coverage-change.md`
- `docs/audit/kolta-scientific-coverage-comparison.json`
- `docs/audit/relationship-real-claims-2026-11-10.json`
- `docs/audit/relationship-real-claims-2026-11-10.md`
- `docs/controlled-generation-experiment-design-2026-11-10.md`
- `docs/index.html`
- `docs/openai-comparison.md`
- `docs/phase2-closeout-2026-11-10.md`
- `docs/posts/2026-11-07.html`
- `docs/prioritized-issues.md`
- `docs/publication.json`
- `docs/refactoring-2026-11-11.md`
- `docs/refactoring-roadmap.md`
- `docs/scientific-relationships-2026-11-09.json`
- `docs/scientific-relationships-2026-11-09.md`
- `experiments/kolta_acceptance/run.py`
- `experiments/kolta_feasibility/README.md`
- `experiments/kolta_feasibility/checklist.json`
- `experiments/kolta_feasibility/ledger-prefix.txt`
- `experiments/kolta_feasibility/ledger.txt`
- `experiments/kolta_feasibility/manifest.json`
- `experiments/kolta_feasibility/packet.json`
- `experiments/kolta_feasibility/pilot.py`
- `experiments/kolta_feasibility/preflight-2026-11-10.json`
- `experiments/kolta_feasibility/preflight-final-2026-11-10.json`
- `experiments/kolta_feasibility/settings.json`
- `experiments/kolta_feasibility/summary.txt`
- `pyproject.toml`
- `src/evaluation/openai_comparison.py`
- `src/evaluation/relationship_experiment.py`
- `src/evaluation/relationships.py`
- `src/evaluation/scientific.py`
- `src/evaluation/scientific_schema.py`
- `src/evidence/pipeline.py`
- `src/evidence/scientific_coverage.py`
- `src/evidence/scientific_sections.py`
- `src/evidence/section_selection.py`
- `src/summarization/llm.py`
- `src/summarization/narrative.py`
- `src/summarization/openai_client.py`
- `src/summarization/providers.py`
- `src/summarization/scientific_summary.py`
- `src/web/digest.py`
- `src/web/scientific_citations.py`
- `tests/fixtures/scientific/benchmark.schema.json`
- `tests/fixtures/scientific/kolta-coverage-candidates.json`
- `tests/fixtures/scientific/kolta-stage1-citation-summary.json`
- `tests/fixtures/scientific/real-claims-2026-11-10/README.md`
- `tests/fixtures/scientific/real-claims-2026-11-10/claims.json`
- `tests/fixtures/scientific/real-claims-2026-11-10/replay.py`
- `tests/fixtures/scientific/relationships/README.md`
- `tests/fixtures/scientific/relationships/experiment.json`
- `tests/test_generate_narrative.py`
- `tests/test_kolta_acceptance.py`
- `tests/test_kolta_feasibility.py`
- `tests/test_numeric_normalization.py`
- `tests/test_openai_provider.py`
- `tests/test_real_relationship_claims.py`
- `tests/test_relationships.py`
- `tests/test_scientific_citations.py`
- `tests/test_scientific_coverage.py`
- `tests/test_scientific_quality.py`
- `tests/test_summary_transparency.py`
- `uv.lock`

Ignored local state

The existing .venv, data/source_cache and .evaluation-runs directories were not staged. No .env file was present in the inspected workspace root. Ignored local artifacts remain outside this checkpoint.

## Remaining implementation limitations

- Crossref still examines at most 200 acquisition positions. Duplicate, metadata/topic and date exclusions do not refill the budget.
- Offset pagination has no verified live snapshot or secondary tie-order guarantee; observable duplication/total drift degrades coverage, while equal-total movement may remain undetected.
- PubMed accessible-result and configured caps, strict complete publication-date requirements, and existing scientific relevance rules remain in effect.
- Exact UTC cache-window signatures intentionally limit rolling-window cache reuse; list-only cache entries cannot reconstruct original acquisition totals/errors.
- Source retry budgets remain bounded, but no hard end-to-end transport duration or live recall improvement is claimed.

Implementation and all unrelated working-tree contents are preserved. Stop after the local checkpoint commit; no push is authorized by this task.

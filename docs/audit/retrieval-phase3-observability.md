# Phase 3.2A: Retrieval Acquisition Observability

Date: 2026-11-11. Primary reference: [Phase 3 diagnosis](retrieval-phase3-diagnosis.md). Status: implemented and verified offline; awaiting review.

## Scope and result

PubMed and ChemRxiv now expose bounded acquisition diagnostics through the existing source-health reporting path. The observations explain provider candidate counts, metadata attrition, date exclusions, route selection and incomplete acquisition coverage. They do not participate in acceptance decisions or change health classifications.

No query terms, date policy, date request bounds, pagination, retrieval limits, route ordering, filters, ranking, cache behavior, dependencies or scientific summarization components were changed. No network requests, paid API calls, commits or pushes were made.

## Changed files

| File | Change |
| --- | --- |
| `src/sources/acquisition.py` (new) | Typed per-route observation model, bounded integer/category serialization, ESearch message categorization and list-compatible Crossref page metadata. |
| `src/sources/pubmed.py` | Observe ESearch Count, returned IDs, request counts, EFetch records, metadata skips, parsed/accepted records, date reasons and limits; retain diagnostics on existing search/fetch failure returns. |
| `src/sources/chemrxiv.py` | Observe Crossref total-results and route-local counts; record the supplying route; retain prior-route observations even when fallback succeeds or parsing fails. |
| `src/sources/outcomes.py` | Optional acquisition observations on SourceResult and an additive acquisition object in diagnostics. Existing outcome logic is unchanged. |
| `src/sources/retrieval.py` | Carry adapter observations into logged/source/aggregate health reports, preserving bounded retry history and attempt numbers without storing observations in caches. |
| `tests/test_acquisition_observability.py` (new) | 34 deterministic cases covering observability, eligibility/health compatibility, limits, fallback isolation, retry/cache behavior and safe serialization. |
| `docs/audit/retrieval-phase3-observability.md` (new) | This implementation and compatibility report. |

Existing unrelated working-tree changes were left intact. Historical diagnosis/findings files and production snapshots were not rewritten.

## Additive diagnostic interface

Instrumented adapters attach observations to SourceResult; list iteration, list equality and JSON serialization still expose only papers. Calling `result.diagnostics()` adds the following object when observations exist:

```json
{
  "acquisition": {
    "successful_route": "chemrxiv.crossref",
    "omitted_route_observations": 0,
    "routes": [
      {
        "route": "chemrxiv.crossref",
        "attempt": 1,
        "provider_total": 300,
        "search_returned_records": 1,
        "requested_records": 200,
        "fetched_records": 1,
        "parsed_records": 1,
        "accepted_records": 1,
        "metadata_skips": {},
        "gate_skips": {},
        "date_rejections": {},
        "provider_messages": {},
        "record_limit": 200,
        "page_limit": 1,
        "pages_requested": 1,
        "requests_attempted": 1,
        "completed": true,
        "coverage_status": "incomplete",
        "coverage_reasons": ["provider_total_exceeds_returned"],
        "search_hits": "nonzero",
        "empty_reason": null
      }
    ]
  }
}
```

This is an illustrative single-route observation, not a live response. In an actual primary-RSS failure followed by Crossref success, the routes array also contains the failed RSS observation and the existing errors array retains the primary error. No totals are summed across alternative routes, since their candidate populations can overlap.

### Counter definitions

| Field | Meaning |
| --- | --- |
| `provider_total` | Sanitized PubMed ESearch Count or Crossref total-results, before local acceptance. Null if missing, malformed or outside the diagnostic integer bound. RSS has no configured provider-wide total. |
| `search_returned_records` | IDs in PubMed IdList, items in the Crossref page, or entries in the parsed feed. Null when no trustworthy parsed response exists. |
| `requested_records` | Number of PubMed IDs passed to EFetch; Crossref requested rows (currently 200). Feed requests have no record-count parameter, so null. PubMed empty IdList means zero. |
| `fetched_records` | PubmedArticle elements in valid EFetch XML, Crossref items, or valid-format feed entries. Zero for a completed empty response; null for an unavailable/unparseable response. Counts are records, not unique studies. |
| `parsed_records` | Records normalized into candidate dictionaries after the adapter's existing metadata and local topic/identity gates, before the date gate. For ChemRxiv, progress already observed before a later parser exception is retained, even though the failed route's records are still discarded as before. |
| `metadata_skips` | First applicable existing skip: missing title, abstract, URL or PMID. Keys are fixed. Multiple missing fields do not count the same record repeatedly. Crossref still uses title as abstract when absent; that is not newly rejected. |
| `gate_skips` | Existing local topic mismatch or Cambridge provider-identity mismatch; observed only, with no change to those gates. |
| `date_rejections` | Route-local existing missing/malformed/ambiguous-timezone/before-window/after-window counts. No rejected payloads or dates are added to logs. |
| `accepted_records` | Route output after the adapter date gate, before the retriever's existing Pydantic validation and date recheck. The existing top-level paper_count remains the final source output count. |
| `requests_attempted` | Adapter transport invocations: ESearch plus EFetch for PubMed, one request for each visited ChemRxiv route. Does not count internal SDK/HTTP retries. |
| `pages_requested`, `page_limit` | Search/feed page attempts and current one-page acquisition policy. PubMed EFetch is a second request, not a second ESearch page. Direct feed parsing without a transport invocation reports zero requests/pages. |
| `record_limit` | Existing PubMed max_results or Crossref rows; null for RSS. No limit is increased. |
| `successful_route` | ChemRxiv route that supplied the returned papers, including a partial parse with usable records. Null if none supplied papers. PubMed has no fallback supplier. This is not a scientific support-verification status. |
| `attempt` | Outer retriever attempt number. Direct adapters default to one. Retry observations are separate, not sums that could imply distinct studies. |

For a completed ordinary parse, fetched records reconcile with normalized candidates plus metadata/gate skips, and normalized candidates reconcile with accepted records plus date exclusions. An interrupted/exceptional parse may leave unprocessed records; the incomplete flag and existing error stage expose that fact rather than inventing skip reasons.

Route accepted counts deliberately remain acquisition facts if later record validation rejects a paper or stale cache supplies data. They are not relabeled to match the final source count. The original source-level validation_rejected_count, date_rejections, paper_count and cache_usage remain available for those later stages.

### Empty results and coverage

- `search_hits: zero` requires an explicit provider total of zero and no positive returned count. A missing total plus an empty IdList/feed/page remains `unknown`.
- `search_hits: nonzero` follows a positive provider total or returned candidate count.
- `empty_reason: zero_search_hits` identifies a completed explicit zero-hit search.
- `empty_reason: zero_eligible_records` identifies a completed acquisition with fetched records but no accepted records, including metadata/topic/date attrition.
- `empty_reason: zero_records_returned` avoids inventing zero-hit semantics when no records were returned but the provider total is unknown or positive.
- `empty_reason: acquisition_incomplete` identifies failed/incomplete acquisition with no accepted records. Nonempty results have no empty reason.
- `coverage_status: incomplete` reports an unfinished acquisition or a provider total exceeding the returned candidate count. `record_limit_reached` is separately reported whenever a known cap is reached, including when the total is unknown.
- `coverage_status: complete` means the known provider total was returned and the adapter completed. It does not mean complete literature recall, useful metadata, relevant science or independent verification.
- Unknown/inconsistent totals and ESearch message categories avoid overclaiming complete coverage. Missing totals produce `unknown`, not a guessed total based on page size. Coverage remains independent of the pre-existing success/empty/partial/failed/cached classifications.

For the diagnosis's PubMed pattern, the new observations can show nonzero search hits, fetched/parsed candidates, zero accepted records, and `{after_window: 73, malformed: 26}`, alongside an unchanged eligible-empty health outcome. The original historical transport payloads are still unavailable; this implementation does not reconstruct them or rewrite that run's manifest.

## PubMed warning/error safety

ESearch diagnostics retain only fixed categories and occurrence counts:

- Warnings: phrase ignored, quoted phrase not found, output message.
- Errors: phrase not found, field not found, top-level ERROR presence.
- Unrecognized category names are collapsed into a count of other categories, without retaining their keys or values.

Message strings, query translation, raw response text, request URLs, email addresses and credentials are never copied into the new diagnostic structure. Messages do not become SourceResult.errors, alter completion, change retries or prevent caching: that would change existing health/cache behavior and is outside this phase. If Entrez raises before returning the search record, only the existing sanitized exception type/stage is available; message text is not recovered from the exception.

The new serializer uses fixed route/category names and bounded nonnegative integers (at most 2^63-1, decimal input strings at most 19 characters). Invalid values become null. It keeps at most 12 route observations, preserves the newest ones, and counts omitted observations. It never serializes arbitrary provider dictionary keys or unbounded lists of messages. Existing legacy error/status serialization is unchanged; extending urllib HTTP-status support remains a separate proposal.

## Compatibility assessment

| Contract / behavior | Assessment |
| --- | --- |
| Public fetcher signatures | Unchanged. Optional observation arguments were added only to internal parsers. |
| Papers and normalized fields | Unchanged; no observation fields are inserted into paper dictionaries. Exact record comparisons cover PubMed and feeds. |
| Provider requests | Same PubMed term, sort, max_results, ESearch/EFetch sequence; same Crossref date/prefix filter, rows, timeout and headers; no new requests. |
| Date handling | Same strict publication source/precision and rolling-window gate. No electronic-date substitution, missing-day inference or server date bound added. |
| Fallback and health | Same route order, first-nonempty return behavior, errors and completion decisions; supplier metadata is additive. |
| Parsing failures | Existing failure/partial behavior retained, including discarding a Crossref route that raises after parsing an earlier valid item. Diagnostics do not salvage papers. |
| SourceResult / legacy sources | Existing callers can ignore the acquisition field. Noninstrumented/older list results and arXiv retain legacy diagnostics without fabricated acquisition facts. |
| Cache | Same keys, payloads, TTL, empty-result caching, stale fallback and write decisions. Cache stores only paper lists and timestamps, not observations. Fresh cache hits therefore omit acquisition when no new attempt occurred. Stale fallback reports failed live attempts separately from cached papers. |
| Persistence / logging | Existing source timer events, aggregate last_report, PipelineRunResult.retrieval and successful publication metadata carry the additive object automatically. No new logger, independent manifest or persistence infrastructure. |
| Scientific pipeline | Evidence selection/classification, scientific prompts, numerical validation, citations, LLM providers, filtering and ranking were not edited. |

An independent offline comparison loaded the pre-change PubMed/ChemRxiv adapters from Git HEAD (both were unchanged at this phase's start). Across nine mocked scenarios, **paper lists and all legacy diagnostic fields were exactly equal** after excluding the additive acquisition object: PubMed zero hits, mixed metadata/dates, incomplete fetch, missing total, search messages; ChemRxiv primary success, Crossref fallback, all-empty and all-failed routes.

## Verification

Tests run in the existing virtual environment with HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1 and PYTHONHASHSEED=0. In-process guards reject socket connect, connect_ex, create_connection and getaddrinfo calls. All provider interactions are mocked; no real endpoint is probed.

| Check | Result |
| --- | --- |
| Focused acquisition/retrieval/filtering/compatibility tests | **112 passed in 11.60 s**; network-guard attempts: **0**. |
| Final full offline regression suite | **733 passed in 84.95 s**; network-guard attempts: **0**. |
| Pre-change adapter equivalence probes | **9/9 matched** paper records and legacy diagnostics; offline. |
| Scoped diff whitespace check | Passed for the implementation files. |
| Reference hash verification | Date handling, taxonomy/filtering/topics, pipeline, cache implementation, settings/wiring, arXiv and historical raw/filtered/clustered snapshots match the prior offline audit. |
| Python compilation | All changed Python files compile. |

The focused run includes `tests/test_acquisition_observability.py`, `test_source_health_and_dates.py`, `test_retrieval_cache.py`, `test_fetch_chemrxiv.py`, `test_fetchers_and_rendering.py`, `test_filter_fallback.py`, `test_deduplication.py`, `test_pipeline_smoke.py`, `test_run_pipeline_helpers.py` and `test_precision_gates.py` (all in tests/).

New regression cases cover explicit empty searches versus all-date-rejected results, missing/invalid totals, metadata skip reasons, exact normalized records, unchanged requests, bounded warning/error counts, unknown-category redaction, incomplete fetches, partial fallback success with no Cambridge call, primary-only success, Cambridge supplier/identity gates, all-empty/all-failed routes, a mid-parse metadata exception, logged health propagation, unchanged fresh/stale cache payloads, bounded retry history and safe JSON serialization.

## Remaining limitations and review boundary

Acquisition remains limited to existing single pages and result caps. The flags explain undercoverage; they do not fix it. RSS totals and original cache acquisition facts remain unknown. Request counts exclude internal retries. Unexpected parser exceptions expose available progress and the existing error stage but do not produce a new record-by-record rejected-data archive. Unknown or generic ESearch messages are classified, not interpreted. Scientific relevance and provider-wide recall still need a labeled benchmark and separately approved retrieval improvements.

The observation structure is bounded; existing legacy diagnostics and response buffering are not redesigned. No new durable manifest is created for runs that do not publish. No endpoint availability claim is made from these offline tests.

Implementation stops here for review. Date-bounded searches, pagination, date-source policy, cache fingerprints, query tuning and endpoint changes remain deferred.

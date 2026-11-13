# Phase 3.3B: Bounded ChemRxiv Crossref Pagination

Date: 2026-11-13. Status: implemented locally for offline review. References: [diagnosis](retrieval-phase3-diagnosis.md), [Phase 3.3A provenance](retrieval-phase3-chemrxiv-provenance.md), [cache/transport policy](retrieval-phase3-cache-transport.md).

## Implementation and changed files

The Crossref fallback now acquires up to 200 provider positions through at most four pages of up to 50 items. Earlier pages survive later request, response-shape or normalization failures. Source health remains partial when acquisition encounters an error, even if retained records are usable. A healthy acquisition stopped by the configured cap retains its existing successful health classification while explicitly reporting incomplete provider coverage.

| File | Change |
| --- | --- |
| `src/sources/chemrxiv.py` | Separate a single REST page request from bounded acquisition; retain the existing normalization loop in a helper; commit successfully normalized pages independently; preserve route order and earlier-route errors. |
| `src/sources/crossref_pagination.py` | Complete and integrate the previously unused local helper: budgets, stable-identifier duplicate detection, repeated-page detection, defensive stop conditions and Crossref-specific coverage observations. This file already existed at phase start. |
| `src/sources/cache_policy.py` | Add ChemRxiv acquisition version, page size, page ceiling and ordering to its compatibility signature. |
| `tests/test_crossref_pagination.py` (new) | Synthetic offline transport, pagination, failure, metadata, version, cache and health regressions. |
| `tests/test_chemrxiv_provenance.py` | Supply paged transport fixtures and expect bounded page parameters while retaining provenance/coverage assertions. |
| `tests/test_acquisition_observability.py` | Update the original single-request assertion to the bounded first page and assert unexpected short-page degradation. |
| `docs/audit/retrieval-phase3-chemrxiv-pagination.md` (new) | This report. |

No dependencies or frameworks were added. Existing unrelated workspace changes were preserved. PubMed/arXiv implementations, scientific queries, topic vocabulary, ranking/filtering, summarization and citation rendering were not modified.

## Inspected request and pagination basis

Before this phase, `_fetch_crossref_items(days_back, rows=200, reference_time=...)` issued one GET to `https://api.crossref.org/works`. Its filter was `from-pub-date:<UTC start day>,until-pub-date:<UTC end day>,prefix:10.26434`; it read `message.items` and the sanitized `message.total-results`. It had no explicit order or pagination. The 200 rows were the total candidate budget, not a per-page allowance to multiply.

The implementation uses the shallow `offset`/`rows` mechanism and `sort=published&order=desc` parameters described by the [Crossref REST API documentation](https://github.com/CrossRef/rest-api-doc). These documentation references were not fetched during this offline phase. The existing local helper already specified shallow offset acquisition; synthetic REST fixtures now explicitly exercise the parameter and response contract. Cursor pagination is unnecessary for an acquisition ending at offset 150.

No live provider behavior or current documentation revision was verified. In particular, no stable secondary ordering among equal publication dates, frozen result-set snapshot, exact total under concurrent updates, or guarantee of full short pages is asserted. The implementation requests publication ordering, preserves returned order, and treats observable inconsistencies conservatively. It invents no secondary sort, cursor format or snapshot token.

The date/prefix filter, request headers, session settings and 30-second Requests timeout remain unchanged. Publication ordering changes the acquisition slice from the provider's former unspecified default; it can change which candidates occupy the cap. It does not change scientific queries or local eligibility.

## Request and item budgets

| Scope | Budget |
| --- | --- |
| One Crossref acquisition | At most four GET attempts; no per-page retries. |
| Page size | At most 50 requested rows; a known remaining total or smaller explicit cap can reduce the final page. |
| Total requested positions | At most 200, including rows requested on a failed call. |
| Default offsets | 0, 50, 100, 150; early stopping can shorten this sequence. |
| Normalization input | At most 200 items before scientific/date rejection; duplicates consume positions and are not replaced. |
| Historical internal `rows` argument | Retained as the whole-acquisition cap, accepting integer values 1–200; invalid values fail before making a session/request. The public ChemRxiv fetch signature is unchanged. |
| Coordinator retries | Existing bounded source retries are unchanged. Default two source attempts permit at most eight Crossref GET attempts across an entirely unsuccessful source fetch. Usable partial records return immediately without replaying the route chain. The existing maximum of three configured outer attempts permits at most twelve. |

Rejected metadata, irrelevant topics, old/future dates and duplicates never increase the request/item budgets. Responses that violate requested row sizes are counted as received, but only the requested prefix is processed; the remainder is explicitly discarded and acquisition stops with partial health. Thus `fetched_records` can exceed the requested budget if the provider sends an oversized response. This is visible as a protocol anomaly, not an increased requested or normalized cap. No hard elapsed-time guarantee is claimed for the existing Requests transport.

## Pagination and coverage semantics

The route sequence remains primary ChemRxiv RSS → Crossref → Cambridge RSS. The first route returning eligible records still ends acquisition. A failed primary RSS remains visible in source/aggregate partial health after successful Crossref pagination. If Crossref produces no eligible records, Cambridge is still attempted. A partial Crossref result containing eligible records returns those records and does not invoke Cambridge.

Crossref pages are collected within the fixed budget, then normalized in page order. A normalization exception discards that page's candidate batch and stops normalization, preserving completed earlier pages. Acquisition may already have fetched subsequent pages before discovering a normalization error; those items are counted as unprocessed. This preserves the established all-or-error normalization behavior within an individual page while preventing a bad later page from erasing earlier pages.

| Diagnostic | Meaning |
| --- | --- |
| `provider_total` | Sanitized query-level `total-results`, before local metadata/topic/date checks. Never a count of scientifically eligible records or a sum of page totals. Missing/malformed totals or observable total drift make it unavailable. |
| `search_returned_records`, `fetched_records` | Total item slots received in list-shaped page responses, including duplicates and explicit discards; unknown-cardinality malformed responses add no invented item count. |
| `requested_records` | Sum of requested page row allowances, including a failed attempt. |
| `record_limit`, `page_limit`, `pages_requested`, `requests_attempted` | Overall item cap, request ceiling and actual page/HTTP attempt counts. |
| `parsed_records` | Candidates successfully constructed by the unchanged metadata/topic normalization loop, before the exact date gate. |
| `metadata_skips`, `gate_skips`, `date_rejections` | Existing fixed metadata/topic/identity/date reasons; no vocabulary or publication policy changes. |
| `accepted_records` | Adapter records surviving the exact publication window; central schema validation remains separate. |
| `metadata_quality`, `potential_truncation` | Phase 3.3A diagnostics retained. Potential truncation can reflect any known provider shortfall, including a failure before reaching the cap. |
| `pagination.duplicate_items`, `unique_items` | Duplicate occurrences suppressed and unique candidate occurrences retained before local metadata/topic/date gates. Items lacking stable identifiers are not merged by title or URL. |
| `pagination.discarded_items` | Received items explicitly discarded because a page contained invalid item shapes or exceeded its row allowance. |
| `pagination.normalized_discarded_items` | Constructed candidates discarded with a page whose later normalization raised; separates these from accepted/date-rejected candidates. |
| `pagination.unprocessed_items` | Unique candidates not accounted for by normalization or metadata/topic exclusions after a normalization failure. |
| `pagination.stop_reason`, `issues` | Fixed names/counts for exhaustion, cap, unknown-total short page, request/parse failure, repetition, unexpectedly empty/short/oversized pages, total drift or page ceiling. |
| `pagination.cap_reached` | Acquisition reached its configured position budget. It does not mean 200 eligible or unique papers exist. |
| `pagination.truncated_by_cap` | True when the cap was reached and the known total exceeds fetched items; false when that condition is absent; null when the cap was reached but the total is unavailable. |
| `pagination.incomplete_due_to_failure` | Acquisition/normalization incomplete because of transport, structural or consistency errors. Cap truncation alone does not set this flag. |

For normal JSON paths, item accounting separates `fetched = unique + duplicates + discarded`, `unique = metadata skips + topic skips + parsed + unprocessed`, and `parsed = accepted + date rejections + normalized discards`. These are adapter counts; they do not include later central schema or scientific filtering.

Stable identifiers use an explicitly provided, syntactically recognized DOI (case-insensitive for duplicate matching), otherwise an explicit preprint/provider identifier. Explicit version and version-ID fields participate in the key, so different explicit versions are not collapsed. Emitted DOI spelling, versions and identifiers retain Phase 3.3A normalization. The first occurrence wins; metadata from duplicates is not merged. Duplicate occurrence marks coverage/health partial because overlap may conceal missing positions. Whole repeated pages are detected by bounded JSON fingerprints or entirely repeated stable identifiers, including reordered pages with changed metadata; acquisition stops early.

Known totals with all positions returned can report `coverage_status=complete`. A larger total at the cap reports `incomplete` coverage with healthy bounded acquisition. Missing/malformed totals retain `unknown` coverage even after a short page. With a known unexhausted total, an empty/short page is incomplete and partial; with no total, a short/empty page ends bounded acquisition without asserting provider exhaustion. Drift and inconsistent totals are explicitly degraded, not silently accepted as complete.

All diagnostic reason names are whitelisted and counts use the existing bounded integer sanitizer. Response bodies, raw exception messages, identifiers, contacts and arbitrary provider strings are not emitted in diagnostics. Phase 3.3A record provenance, explicit DOI/version data, title-fallback flags and text normalization remain intact.

## Cache and interface compatibility

The list-compatible result and normalized paper schema are unchanged. The complete Crossref normalization loop was moved without AST changes. AST comparisons also confirm nine existing helper/feed functions are unchanged, including scientific matching and publication-date extraction. No publication date is inferred from posted/updated metadata.

Only the ChemRxiv cache profile gains `crossref_acquisition=crossref-offset-published-v1`, page size, maximum pages and requested ordering. The existing 200-item profile value is retained. Phase 3.3A signatures safely miss on fresh/stale lookup, preventing an old unspecified-order acquisition from satisfying the new policy. New matching signatures retain the existing TTL, exact-window, stale and partial-write rules. Healthy capped acquisitions remain cacheable, as before; partial acquisitions cannot overwrite an earlier healthy cache. Cached papers retain route/identifier/abstract metadata, but the list-only cache still cannot replay original acquisition totals/errors/traces. PubMed/arXiv profiles are unchanged.

## Before/after offline fixture comparisons

A disposable offline script loaded the exact phase-start ChemRxiv module from a temporary copy and supplied both versions the same synthetic item sequence, totals and fixed April 7, 2026 UTC reference time. Mock HTTP slicing used each implementation's requested rows/offset. These are controlled fixtures, not historical provider responses or live recall measurements.

| Fixture | Accepted before → after | Crossref requests before → after | Health before → after | Result |
| --- | --- | --- | --- | --- |
| One page, 8 items | 8 → 8 | 1 → 1 | success → success | All normalized dictionaries identical. |
| Multiple pages, 75 items | 75 → 75 | 1 → 2 | success → success | All normalized dictionaries identical. |
| 501 reported matches, 200 supplied positions | 200 → 200 | 1 → 4 | success → success | All normalized dictionaries identical; cap remains 200. |
| Mixed metadata, date, HTML and version fields | 2 → 2 | 1 → 1 | success → success | All normalized dictionaries and date rejections identical. |
| Duplicate DOI across pages | 60 → 59 | 1 → 2 | success → partial | Intentional duplicate suppression and incomplete-coverage reporting. |
| Valid first 50, malformed title on next page | 0 → 50 | 1 → 2 | partial → partial | Earlier valid page now survives; Cambridge is unnecessary once Crossref supplies eligible records. |

The comparison recorded zero network attempts. Publication ordering is asserted in transport fixtures; no claim is made that adding explicit ordering preserves the former live first-200 slice.

## Offline verification

Tests run in the existing virtual environment with `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `PYTHONHASHSEED=0` and in-process socket guards on connect, connect_ex, create_connection and getaddrinfo. Provider/paid-generation calls are mocked. Existing CLI subprocess cases replace pipeline execution and use temporary directories; they inherit offline environment settings.

| Check | Result |
| --- | --- |
| Final focused suite | **329 passed in 42.03 s**, network attempts **0**. |
| Full offline suite | **950 passed in 233.65 s (3:53)**, network attempts **0**. |
| Before/after fixture comparison | Six scenarios verified; four identical normalized outputs and two specified pagination/deduplication changes; zero network attempts. |
| Eligibility preservation | Complete Crossref normalization loop and nine existing helper/feed functions are AST-identical to phase start. |
| Scope and static checks | Five existing files modified, two added; **249 other captured files unchanged**. All six changed/added Python files compile; scoped whitespace checks pass. Final preservation check repeated after the full suite. |

Focused files include `test_crossref_pagination`, `test_chemrxiv_provenance`, `test_fetch_chemrxiv`, `test_acquisition_observability`, `test_cache_transport`, `test_source_health_and_dates`, `test_fetchers_and_rendering`, `test_retrieval_cache`, `test_pubmed_pagination`, `test_pubmed_date_bounds`, `test_filter_fallback`, `test_deduplication`, `test_pipeline_smoke`, `test_run_pipeline_helpers` and `test_precision_gates` under `tests/`.

Coverage includes one/multiple/zero pages, exact and exceeded caps, smaller explicit budgets, malformed totals, unknown totals at cap, duplicate DOI/provider IDs, distinct explicit versions, missing IDs, repeated/reordered pages, empty/short/oversized/malformed pages, HTTP 503/timeouts, normalization failure, total drift, metadata/topic/date rejection, RSS 403 recovery, Cambridge fallback, all routes failing, normalized metadata, source/aggregate health, cache migration and partial-cache protection.

## Remaining limitations

1. Total provider coverage remains bounded at 200 positions. Pagination splits the existing budget; it does not increase the candidate count or establish improved scientific recall.
2. Offset pagination is not a frozen snapshot. Equal-date ties and equal-total concurrent changes can still omit or repeat unseen records. Observable duplication/drift is detected; unobservable movement is unresolved. No secondary sort or snapshot guarantee was invented.
3. Provider totals describe the date/prefix query, not independently verified ChemRxiv identity or local scientific relevance. Missing totals stay unknown; short-page stopping without totals is a bounded acquisition convention, not proof of completeness.
4. Different explicit versions remain separate. Missing/invalid stable IDs prevent identifier-based duplicate detection; exact repeated-page fingerprints offer only a limited additional safeguard.
5. Malformed normalization still discards its individual page, with explicit normalized-discard/unprocessed counts. Earlier pages survive; no speculative per-field repair, invented dates or missing identifiers are introduced.
6. More individual HTTP attempts are possible than with the former single request; each remains under the existing transport timeout and bounded source retry policy. No live latency, availability, provider consistency or recall experiment was performed.
7. Cache migration intentionally causes a ChemRxiv miss. Cache hits retain per-record provenance but cannot reconstruct acquisition coverage from the existing paper-list format.

No live network requests, paid API calls, commits or pushes were made. Implementation stops after offline verification for review.

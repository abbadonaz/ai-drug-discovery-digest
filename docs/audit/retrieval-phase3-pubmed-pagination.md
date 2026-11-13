# Phase 3.2C: Bounded PubMed Pagination and Coverage Reporting

Date: 2026-11-12. References: [Phase 3 diagnosis](retrieval-phase3-diagnosis.md), [acquisition observability](retrieval-phase3-observability.md), [date-bounded retrieval](retrieval-phase3-pubmed-date-bounds.md). Status: implemented and verified offline; awaiting review.

## Implementation and scope

PubMed now interleaves ESearch pages and EFetch batches, preserving papers acquired before a later failure. Each ESearch specifies retstart and a page-sized retmax, the unchanged scientific QUERY, sort="pub date", datetype="pdat" and the same UTC calendar mindate/maxdate on every page. Count supplies the provider-wide total for this date-bounded query. No history server, query expansion or date partitioning was introduced.

Inspection confirmed that max_results previously capped the complete candidate ID list before metadata/date exclusions. It remains an **overall candidate acquisition cap**, rather than a per-page limit or a target number of eligible papers. Production still configures 100; direct calls still default to 200 and a 14-day lookback. Metadata or date rejections do not trigger fetching additional positions beyond that cap.

### Changed files

| File | Change |
| --- | --- |
| `src/sources/pubmed.py` | Bounded pagination, per-page fetching, stable PMID ordering, deduplication, response checks, retention on failure and sanitized PubMed-specific urllib status reporting. Existing article normalization moved into a helper without changing its fields/date rules. |
| `src/sources/pubmed_acquisition.py` (new) | PubMed-only extension of the Phase 3.2A observation model, including unique-ID counters, budgets, termination reason and detailed coverage state. |
| `tests/test_pubmed_pagination.py` (new) | 41 deterministic cases covering pagination, budgets, irregular pages, partial responses, transport/parse failures, diagnostics and compatibility. |
| `tests/test_pubmed_date_bounds.py` | Existing request assertions now include retstart=0; default-cap assertion distinguishes page retmax from the unchanged overall cap. |
| `tests/test_acquisition_observability.py` | Existing exact ESearch assertion includes retstart=0. Other assertions are retained. |
| `docs/audit/retrieval-phase3-pubmed-pagination.md` (new) | This report. |

No changes were made to ChemRxiv, arXiv, scientific query vocabulary, date extraction/precedence, scientific summarization, evidence selection, citation rendering, filtering, ranking, cache implementation/identity or retriever retry policy. The shared acquisition model, SourceResult and retrieval coordinator were also left unchanged; the PubMed subclass survives their existing observation propagation and dataclass copying.

## Request and record budgets

The internal batch size is 50 IDs. Let C be the configured max_results and E=min(C, 10,000). The 10,000 bound respects the documented PubMed ESearch accessible-result ceiling. Larger configured caps are reported honestly with effective_record_limit=10,000 and provider_limit termination when that ceiling truncates the provider result set; no search splitting is attempted.

For E>0, at most ceil(E/50) ESearch pages and the same number of EFetch batches are attempted. Each page requests at most the remaining acquisition positions, so the sum of requested page sizes is at most E. Offsets advance by the requested page size, without retrying positions to compensate for duplicates, malformed metadata or local date rejection. For C=0, one retmax=0 count-only ESearch is permitted and no EFetch occurs. Invalid caps (negative, boolean, non-integer or outside the diagnostic integer bound) raise a fixed ValueError before acquisition.

| Configuration | Search page budget | Fetch batch budget | Maximum adapter request invocations | Maximum distinct requested PMIDs / returned papers |
| --- | --- | --- | --- | --- |
| Production C=100 | 2 | 2 | 4 | 100 |
| Direct default C=200 | 4 | 4 | 8 | 200 |
| C=0 | 1 count-only | 0 | 1 | 0 |
| C=10,000 or larger | 200 | 200 | 400 | 10,000 |

These are **adapter invocations**, matching Phase 3.2A requests_attempted semantics. Biopython's existing internal rate limiting/retries remain active (installed max_tries default: three), so HTTP attempts can multiply those counts. The retriever's existing two outer attempts can apply to failed sources with no eligible output; partial sources with usable papers retain data and are not retried wholesale. No additional retry layer was added. The budgets do not establish a wall-clock latency bound or change existing timeout behavior.

Provider misbehavior can produce more raw XML elements or duplicate observations than requested. Raw counters expose that discrepancy; distinct requested/fetched/accepted PMIDs remain bounded. Oversized ESearch pages are processed only up to the requested span and mark acquisition incomplete. Unrequested EFetch PMIDs are excluded and reported. HTTP body buffering itself is unchanged.

Reference mechanism: [NCBI ESearch parameters](https://www.ncbi.nlm.nih.gov/books/NBK25499/#chapter4.ESearch), including retstart, retmax, Count and PubMed's accessible-result limit. No documentation or provider endpoint was fetched in this offline stage.

## Pagination and stopping rules

1. Request a page with retstart=offset and retmax=min(50, remaining overall positions). Read/sanitize Count and warning/error categories without retaining response text, queries, contact addresses or raw exception messages.
2. Validate IDs and retain their first-discovered ordering. A PMID is requested through EFetch at most once per adapter invocation. Invalid/repeated IDs are counted separately.
3. Fetch new IDs from that page. Parse valid article metadata, retain the first record for each requested PMID, and order output by ESearch discovery order even if EFetch returns another order.
4. Stop after the provider total is reached, the configured/provider cap is reached, or an acquisition anomaly occurs. A later-page error cannot erase earlier candidates. The unchanged publication-window filter is applied to all retained candidates before returning papers.

Known totals: a short/empty page that cannot account for the expected result set, a fully repeated page, or insufficient distinct IDs when the positional budget ends is explicit incomplete acquisition. No later page is requested after such an anomaly. If Count changes between pages, available current-page records are retained, acquisition is marked partial and the first provider total remains the reported reference total.

Missing/malformed totals: pagination can continue inside the fixed cap. A short or empty page ends acquisition with **unknown** completeness; it is not proof of zero provider hits or provider exhaustion. A fully repeated page is an explicit failure even when Count is unknown. If any later page lacks a valid total, coverage remains unknown rather than inferring a total from page size.

Requests and XML failures stop further acquisition. Missing expected PMIDs in otherwise valid EFetch XML produce IncompleteResponse while preserving both prior batches and valid records in the current response. An individual article parsing exception is counted and sanitized; other parseable records in that current batch survive, then pagination stops. Missing title/abstract/PMID remains an ordinary metadata skip, separately counted as before. No LLM or heuristic recovery of malformed XML is attempted.

Warnings remain fixed-category observations and do not independently change health or cache decisions. They prevent an unqualified complete-coverage claim. Counts of message occurrences can increase across pages; no message content is logged. Rate-limit/transient exceptions exhausted by the SDK are reported with sanitized stage/type and numeric status when available, including urllib HTTPError.code for 429/503. No immediate unbounded retry is performed.

## Counters, exclusions and coverage

All existing Phase 3.2A fields remain present. New fields apply only to PubMed observations.

| Field | Meaning |
| --- | --- |
| provider_total | First page's safely parsed ESearch Count, for the date-bounded query; never summed across pages. Missing/malformed is null. |
| search_returned_records | Raw ID observations across responses, including repeated IDs. |
| ids_discovered | Distinct valid PMIDs discovered within the overall positional budget. |
| requested_records | Distinct IDs included in attempted EFetch requests. |
| fetched_records | Raw PubmedArticle elements in valid fetched XML, including duplicate or unexpected rows. |
| unique_records_fetched | Distinct requested PMIDs present in parsed XML, including records later skipped for missing metadata. |
| parsed_records | Distinct candidate dictionaries successfully normalized before date filtering. |
| accepted_records | Papers eligible after the unchanged local publication-date gate. Final source paper_count still reflects retriever validation/date rechecks. |
| metadata_skips / date_rejections | Existing fixed metadata and date reasons; no rejected scientific text is retained in diagnostics. |
| duplicate_ids / invalid_ids | Search-ID exclusions; these do not cause compensating extra positions beyond the cap. |
| duplicate_records / unrequested_records / parse_errors | XML-level exclusions or parse failures, distinct from metadata/date attrition. |
| record_limit / effective_record_limit | Original configured cap / cap after the PubMed accessible-result ceiling. |
| search_positions_requested | Sum of page retmax values; positions requested, not a count of results received or studies. |
| batch_size / page_limit / request_limit | Fixed per-batch size and overall logical acquisition budgets. |
| pages_requested / fetch_batches_requested / requests_attempted | Observed search, fetch and combined adapter invocations. |
| termination_reason | Fixed reason: provider exhausted, configured cap, provider limit, missing total, request failure or specific page/response anomaly. |

coverage_status preserves the Phase 3.2A values complete/incomplete/unknown; its total comparison now uses unique discovered IDs rather than raw repeated observations. Additive coverage_detail distinguishes:

| coverage_detail | Meaning and health |
| --- | --- |
| complete | Known result set accounted for by distinct IDs and completed fetches; no unresolved search messages. This does not assert useful metadata, relevance or population-wide literature recall. |
| truncated | Configured cap or provider ceiling reached below the reported total. Legacy coverage_status remains incomplete. With usable papers and no errors, health remains success, as for earlier capped acquisition. |
| incomplete | Request, parse, count-consistency or pagination failure. Health is partial when eligible records survive; failed if no eligible records survive, following the existing SourceResult classification. |
| unknown | Missing/inconsistently available totals or unresolved provider search messages prevent a completeness claim. A completed usable acquisition can still have success health. |

Explicit Count=0 remains zero_search_hits. Fetched candidates all excluded by metadata/date rules remain zero_eligible_records. A cap of zero with a positive provider total is truncation, not a zero-hit search. Date eligibility remains the existing complete journal PubDate with midnight-UTC precision and the exact shared rolling window. Electronic publication, revision and indexing dates do not substitute.

Diagnostic keys and termination reasons are fixed; new integers use the existing bounded serializer. Distinct sanitized error entries are deduplicated and limited to 16, with errors_omitted counting overflow. No per-page raw bodies, PMID lists, emails, API keys or raw exception messages are added to logs. Retry traces retain the existing 12-observation limit.

## Before/after fixture results

The saved Phase 3.2B working-tree adapter and the new adapter were run against the same deterministic mock provider. For concise fixtures, C=4 and the new internal batch size was set to two **in the test process only**. The provider honors retstart/retmax; all timestamps/query terms are fixed. These are synthetic fixtures, not recovered historical PubMed responses or live recall measurements.

| Fixture | Phase 3.2B: papers / health / requests | Phase 3.2C: papers / health / requests | Coverage/result |
| --- | --- | --- | --- |
| Four valid records | 4 / success / 2 | 4 / success / 4 | Same PMID order and eligibility; complete. |
| Ten matches, cap four | 4 / success / 2 | 4 / success / 4 | Same IDs; new detail explicitly says truncated. |
| Zero matches | 0 / empty / 1 | 0 / empty / 1 | Complete zero-hit search. |
| Four records, missing total | 4 / success / 2 | 4 / success / 4 | Same papers; unknown completeness in both. |
| One valid, one future date, one missing date, one missing title | 1 / success / 2 | 1 / success / 4 | Same accepted PMID and existing metadata/date policy. |
| Fetch containing PMID 3 times out | 0 / failed / 2 | 2 / partial / 4 | Smaller successful first batch now survives failure of the later batch. |
| PMID 4 absent from XML | 3 / partial / 2 | 3 / partial / 4 | Available records retained; incomplete response is explicit. |
| Search returns 1,2,1,2 | 4 including duplicates / success / 2 | 2 distinct / partial / 3 | Duplicate PMID output removed; reported total four cannot be accounted for by two distinct IDs. |

New tests separately reverse EFetch record order and insert duplicate XML records: output follows first-discovered search order and contains one record per PMID. The existing exact normalized-record assertion from Phase 3.2A still passes.

## Offline verification

All provider calls were mocked. Tests ran with HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1, PYTHONHASHSEED=0 and in-process socket guards on connect, connect_ex, create_connection and getaddrinfo. The new pagination tests also install their own guards.

| Check | Result |
| --- | --- |
| Focused pagination/date/observability/source/cache/downstream compatibility suite | **173 passed in 16.49 s**; recorded network attempts: **0**. |
| Full offline regression suite | **794 passed in 81.87 s**; recorded network attempts: **0**. |
| Controlled before/after provider fixtures | Eight scenarios completed offline; results above. |
| Actual batch-size budget probes | C=100: two searches/two fetches, 100 papers; C=200: four searches/four fetches, 200 papers. Both complete. |
| Scope/hash verification | Only pubmed.py and its two existing exact-request test files changed among 132 pre-existing source/test/data/audit files; the other **129 match**. Added the PubMed observation subclass, pagination tests and this report. |
| Date/abstract extraction and static checks | Extraction function ASTs match Phase 3.2B; changed Python files compile; scoped whitespace checks pass. |

The focused suite includes test_pubmed_pagination, test_pubmed_date_bounds, test_acquisition_observability, test_source_health_and_dates, test_retrieval_cache, test_fetch_chemrxiv, test_fetchers_and_rendering, test_filter_fallback, test_deduplication, test_pipeline_smoke, test_run_pipeline_helpers and test_precision_gates (all under tests/).

The 41 new cases cover single/multiple pages, exact cap and uneven final page, provider total above cap, zero hits/cap, unavailable totals, duplicates/repeated/empty/short pages, record ordering, metadata/date exclusions, oversized responses, invalid IDs, individual parse errors, partial EFetch, malformed XML, later ESearch/EFetch failures, 429/503/URL/timeout errors, warning safety, changing totals, provider ceiling, invalid budgets, and existing cache/health propagation.

## Remaining limitations and recommendation

- Offset pagination is not a frozen provider snapshot. Count drift and duplicates are detected, but equal-count result changes could still omit unseen papers. No history-based snapshot or live consistency experiment was added.
- PubMed pdat indexing can differ from the journal PubDate used locally. The existing strict date exclusions and date-bounded-query limitations remain; this phase does not recover ambiguous publication dates.
- More batches mean more request overhead within the same record cap. SDK retries and existing timeout behavior can still increase latency. No additional retry layer or timeout policy was introduced.
- Unknown totals remain unknown after short/empty pages or cap termination. The 10,000-ID ceiling prevents claiming complete retrieval beyond the accessible result window.
- Original normalized-paper caches still bypass fresh requests and do not persist acquisition facts. Cache keys, TTL, healthy/empty caching and stale fallback are unchanged; partial results continue not to replace a healthy snapshot.
- Raw XML/body buffering and the historical lack of rejected-record payload archives are unchanged. Bounded counts/error categories provide explanations without retaining scientific response bodies or credentials.

Recommendation: accept this phase against the requested offline criteria; focused and full regression verification passed. Review separately before any live provider experiment. It retains the configured overall cap and scientific eligibility rules, reports truncation/unknown/incomplete coverage explicitly, and preserves eligible data on later failure. No live requests, paid calls, commits or pushes were made.

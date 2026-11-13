# Phase 3.3A: ChemRxiv Retrieval Provenance and Metadata Reliability

Date: 2026-11-13. Status: implemented locally; offline verification results below. References: [Phase 3 diagnosis](retrieval-phase3-diagnosis.md), [Phase 3.2D cache and transport](retrieval-phase3-cache-transport.md).

## Implementation and changed files

ChemRxiv records now identify their supplying route, explicit identifiers/version metadata, and title-as-abstract fallback. Route diagnostics add bounded metadata-quality counts and an explicit potential-truncation indicator. Existing scientific gates execute on their original inputs before output text is normalized.

| File | Change in this phase |
| --- | --- |
| `src/sources/chemrxiv.py` | Attach additive metadata to RSS/Crossref records; normalize stored titles/abstracts after existing gates; use the ChemRxiv-specific observation subclass. |
| `src/sources/chemrxiv_metadata.py` (new) | Standard-library text conversion, explicit identifier handling, bounded metadata-quality counters and truncation reporting. |
| `src/sources/cache_policy.py` | Add a metadata-version component only to the ChemRxiv compatibility profile. |
| `tests/test_chemrxiv_provenance.py` (new) | Offline route, metadata, scientific-text, date, cap, diagnostic and cache/schema regressions. |
| `tests/test_acquisition_observability.py` | Extend one exact RSS record assertion with the new additive fields; retain existing acquisition-count assertions. |
| `docs/audit/retrieval-phase3-chemrxiv-provenance.md` (new) | This report. |

No dependencies, shared schemas or source-health rules were changed. Earlier workspace changes were preserved.

The implementation, tests and this report were already present at the start of the November 13 review. This pass inspected them against the requested requirements, extended text normalization to separate headings/table cells and JATS section boundaries, and added adapter/coordinator regressions. Files modified during this pass: `src/sources/chemrxiv_metadata.py`, `tests/test_chemrxiv_provenance.py` and this report. The other phase files listed above were preserved as found.

## Metadata and provenance definitions

| Record field | Meaning |
| --- | --- |
| `source` | Remains `chemrxiv`, independent of supplying route. |
| `retrieval_route` | Exact supplying adapter: `chemrxiv.rss`, `chemrxiv.crossref` or `chemrxiv.cambridge`. |
| `abstract_missing` | Whether the existing Crossref parser lacked a usable abstract and used its existing title fallback. Accepted RSS records remain false: RSS entries missing abstracts are still skipped. |
| `abstract_source` | `provider` or `title_fallback`. This describes origin, not independent scientific verification. |
| `doi` | Explicit, syntactically recognized provider DOI. Accepts DOI fields, PRISM DOI, or a DOI explicitly supplied as a DC identifier/GUID/Atom ID. Removes only an explicit `doi:`/DOI-resolver prefix; preserves suffix, case and version information. |
| `doi_status` | `missing` or `malformed` if no usable explicit DOI exists; omitted when `doi` is present. Identifier defects do not reject a paper. |
| `preprint_id`, `version`, `version_id` | Preserved only from matching explicit provider fields, as strings. No version is derived from a DOI suffix or an article URL. |
| `source_identifier` | Explicit feed ID/GUID/DC identifier. An opaque identifier or URL is not relabeled as a preprint ID. |

No identifier is reconstructed from a title, date or article-details URL. No DOI lookup is made. Distinct explicit versions remain distinct adapter records; this phase introduces no merging or deduplication change. Explicit identifiers are provider assertions, not independently authenticated identities. The existing Cambridge identity heuristic and Crossref prefix scope are unchanged.

### HTML and scientific text

Stored text uses Python's HTMLParser, with entity conversion, whitespace normalization and separators at paragraph/block, heading, table-cell and supported JATS section boundaries. Adjacent table cells containing `IC50` and `5 µM` become `IC50 5 µM`, preserving the distinction between label and value. Inline markup stays contiguous: `H<sub>2</sub>O` becomes `H2O`, rather than `H 2 O`; mathematical signs, decimal text, Unicode and comparisons remain text. Tags, attributes and comments are not emitted as markup. Escaped literal angle brackets remain literal text and are not reparsed.

This is a plain-text conversion, not a replacement for output escaping. Script/style contents are inert text; nothing is executed or fetched, and existing HTML-renderer escaping remains necessary and unchanged. Rich formatting such as superscript/subscript positioning is flattened; MathML/equation layout is not reconstructed.

The legacy `_strip_html` and all lexical/identity checks remain unchanged and run before conversion of emitted fields. A regression confirms that cleanup which joins a split keyword cannot newly admit a paper. Normalized output text can nevertheless produce different downstream features for previously markup-bearing records; downstream filtering/ranking code, vocabulary and thresholds have not changed. No claim of identical embeddings for corrected text is made.

## Routes, counters and coverage

The first nonempty eligible result still ends acquisition:

```mermaid
flowchart LR
    R[Primary ChemRxiv RSS] -->|error or no eligible records| X[Crossref: one request, rows 200]
    X -->|error or no eligible records| C[Cambridge RSS]
    R -->|eligible records| P[Records carry supplying retrieval_route]
    X -->|eligible records| P
    C -->|eligible records| P
    P --> H[Source diagnostics retain earlier errors and successful_route]
```

The source-level `acquisition.successful_route` introduced in Phase 3.2A remains authoritative for that acquisition. Each returned paper now carries the same attribution. A primary 403 followed by usable Crossref records still yields `partial`, with the sanitized RSS failure retained. An empty healthy primary followed by healthy Crossref records still yields `success`. Usable bozo/partial RSS remains partial and stops fallback, as before. Request headers, sessions, URLs, route order, timeouts and retry behavior were not changed; there is no new 403 bypass.

| Diagnostic | Definition / scope |
| --- | --- |
| `provider_total` | Crossref `total-results`, when a bounded valid nonnegative integer; RSS totals remain unavailable. |
| `search_returned_records`, `fetched_records` | Number of provider items returned for that route, before gates. No claim that this is the complete provider corpus. |
| `requested_records`, `record_limit` | Crossref request row limit remains 200. RSS has no new acquisition cap. |
| `parsed_records` | Existing semantics: candidates surviving required metadata and lexical gates, before exact local date eligibility. This is not a count of every JSON/XML item decoded. |
| `metadata_skips` | Existing missing-title, missing-abstract (RSS) and missing-URL exclusions; first applicable reason per item. |
| `gate_skips` | Existing topic/identity mismatch counts. |
| `date_rejections` | Existing exact-window missing/malformed/ambiguous-timezone/before/after counts. |
| `accepted_records` | Papers surviving the adapter's exact publication window. Subsequent central schema/filtering gates remain separate. |
| `metadata_quality` (new) | Fixed whitelist: missing/malformed DOI, missing abstract and title fallback. Counts apply to candidates reaching record construction, before date eligibility. These describe nonfatal quality issues, not extra exclusions. RSS abstract exclusions remain in `metadata_skips`. |
| `potential_truncation` (new) | True for a known provider-total shortfall, or when total is unknown and the request cap is reached; false if neither is observed; null when insufficient information exists. False does not establish complete scientific coverage. |

Existing `coverage_status`, `coverage_reasons`, `completed`, page/request counts, `search_hits` and `empty_reason` are retained. Known total 501 with one returned item is incomplete with potential truncation; unknown total at 200 items is unknown with potential truncation; known total 200 with 200 returned items is complete within that provider response. Provider completion does not mean all returned items were eligible. No Crossref pagination, additional requests or scientific-query changes were introduced.

Diagnostic serialization emits only fixed quality reason names and positive bounded integer counts; malformed/unknown keys and oversized counts are omitted. The inherited bounded count/status sanitizers remain in use. Identifiers, provider bodies, exception messages, email addresses, credentials and arbitrary provider strings are not copied into these diagnostics.

## Cache and public-interface compatibility

PaperRecord already allows additional fields; its public required fields and serializers are unchanged. The new record fields survive schema validation and JSON source-cache roundtrips. Existing consumers that use the original keys continue to work. Optional null legacy fields may still be omitted by the existing schema serializer.

Only the ChemRxiv acquisition profile gains `metadata_version=chemrxiv-metadata-provenance-v1`. A previously signed cache without that component safely misses, preventing reuse of records missing the new attribution. New compatible empty/nonempty caches, TTL, exact-window matching, stale rules and partial-result write protection retain Phase 3.2D behavior. Other provider profiles are unchanged. Cache hits preserve stored per-paper attribution but still cannot reconstruct original source-level totals/errors/route traces from the existing list-only cache format.

## Offline verification

Runs use the existing virtual environment, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `PYTHONHASHSEED=0`, deterministic provider mocks and socket guards blocking connect, connect_ex, create_connection and getaddrinfo.

| Check | Result |
| --- | --- |
| Focused regression suite | **278 passed in 37.27 s**, network attempts **0**. |
| Full offline suite | **899 passed in 346.04 s (5:46)**, network attempts **0**. |
| Scope verification | Exactly three files modified during this review; **251 of 254 captured source/test/data/doc files match their review-start SHA-256 hashes**, with no captured files missing. |
| Syntax and whitespace | Five phase Python files parse successfully; modified files have no trailing whitespace. |

Focused files: test_chemrxiv_provenance, test_fetch_chemrxiv, test_acquisition_observability, test_cache_transport, test_source_health_and_dates, test_fetchers_and_rendering, test_retrieval_cache, test_pubmed_pagination, test_pubmed_date_bounds, test_filter_fallback, test_deduplication, test_pipeline_smoke, test_run_pipeline_helpers and test_precision_gates (under tests/).

The full run includes the existing CLI subprocess exit-code cases, which run a mocked pipeline in temporary directories. Socket guards count attempts in the pytest process; those subprocesses inherit offline environment settings and replace pipeline execution before invoking the CLI. No production pipeline acquisition or publication was run.

Route fixtures exercise primary success, primary 403/Crossref success, primary empty/Crossref success, Crossref empty/Cambridge success, all routes failing, and primary date rejection/Crossref success. These verify route order, supplying attribution, error retention and health classifications offline; they do not establish live provider availability or scientific recall. The coordinator regression additionally verifies that a Crossref recovery after primary HTTP 403 retains its metadata and source/aggregate partial health, reports the provider shortfall, and does not create a healthy cache entry.

Regressions additionally cover partial RSS entries, absent Crossref abstracts, HTML/JATS and entities, scientific symbols, headings and table boundaries through both RSS and Crossref adapters, malformed/absent DOI, missing/partial/invalid/future dates, explicit versions without merging, RSS GUID/DC/PRISM identifiers, known/unknown totals at the cap, bounded diagnostic serialization, unchanged lexical admission, and metadata survival through normalized records/signed caches.

## Remaining limitations and acceptance recommendation

1. Crossref still retrieves only the first 200 items, without pagination or a route union. Provider/indexing coverage and sort stability are not established offline. RSS can be truncated upstream without a total.
2. Earlier route failures remain partial health even when a later route supplies usable papers. Source health and acquisition completeness retain separate meanings.
3. Missing/partial publication dates are still rejected; posted/updated dates do not rescue them. Structural provider payload failures still fail their route rather than introducing new per-item salvage behavior.
4. Only explicit recognized identifier fields are preserved; absent version/preprint metadata stays absent. No external identity validation or version reconciliation is attempted.
5. HTML-to-text conversion preserves text rather than rich scientific layout, and output escaping remains required. Eligibility gates intentionally retain their historical normalization behavior in this phase.
6. Cache metadata migration causes a deliberate ChemRxiv miss; historical files are not rewritten. Cached record provenance is available, but cached source-level coverage remains limited by the existing cache format.

Recommendation: review for acceptance against the offline criteria. No live network requests, paid API calls, commits or pushes were made. No PubMed/arXiv implementation, scientific queries, date-policy rules, filtering/ranking code, summarization or citation rendering was changed. Stop here for review.

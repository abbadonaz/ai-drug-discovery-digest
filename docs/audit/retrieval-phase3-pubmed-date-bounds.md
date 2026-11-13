# Phase 3.2B: PubMed Date-Bounded Candidate Retrieval

Date: 2026-11-12. References: [retrieval diagnosis](retrieval-phase3-diagnosis.md), [Phase 3.2A observability](retrieval-phase3-observability.md). Status: implemented and verified offline; awaiting review.

## Implementation

PubMed ESearch now receives three additional parameters derived from the adapter's existing shared UTC PublicationWindow:

```python
datetype="pdat",
mindate=window.start.strftime("%Y/%m/%d"),
maxdate=window.end.strftime("%Y/%m/%d"),
```

The bounds include the calendar dates containing both window endpoints. PublicationWindow.recent normalizes the reference timestamp to UTC before computing the start, so formatting these endpoints uses UTC even when the caller supplied a different timezone offset. The existing exact timestamp filter remains the final eligibility gate, both in the adapter and at the retriever boundary.

The new parameters constrain the provider's candidate search. Scientific search terms, sorting, result caps, one-page acquisition, EFetch requests and record normalization are unchanged. Only the candidate request is narrower; the publication-date eligibility policy is unchanged. Real candidate populations, totals and resulting paper counts can therefore differ from earlier unbounded searches.

### Changed files

| File | Change |
| --- | --- |
| `src/sources/pubmed.py` | Add pdat, mindate and maxdate to the existing ESearch call, with a comment identifying the local eligibility gate. |
| `tests/test_pubmed_date_bounds.py` (new) | 20 deterministic cases for UTC calendar bounds, strict local boundaries, alternative dates, diagnostics, health and limits. |
| `tests/test_acquisition_observability.py` | Update one exact ESearch-call assertion to include the three new parameters; retain its exact normalized-record and diagnostic assertions. |
| `docs/audit/retrieval-phase3-pubmed-date-bounds.md` (new) | This implementation, compatibility and verification report. |

No changes to ChemRxiv, arXiv, scientific queries, pagination, cache identity/behavior, filtering, ranking, LLM providers or scientific summarization were made. Earlier working-tree changes were preserved.

## Captured ESearch parameters before and after

Both versions were executed offline with mocked Entrez responses, using the historical run's reference timestamp `2026-11-07T18:57:42.409734+00:00`, a seven-day lookback and max_results=100. The before version was captured from the actual Phase 3.2A working-tree source before this phase's edit, including its acquisition diagnostics.

| Parameter | Before: Phase 3.2A | After: Phase 3.2B |
| --- | --- | --- |
| db | pubmed | pubmed |
| term | Existing QUERY, identical contents | Existing QUERY, identical contents |
| retmax | 100 | 100 |
| sort | pub date | pub date |
| datetype | Absent | pdat |
| mindate | Absent | 2026/10/31 |
| maxdate | Absent | 2026/11/07 |
| retstart / pagination parameters | Absent | Absent |

The captured term string has SHA-256 `3b0018ca38a51a3a15b5651a25c0978ca1f6bbab9fea79b5f4c10b87d6ea4c24` in both versions. The table represents adapter keyword arguments; it excludes transport-added contact information. No live ESearch request was sent and no credentials or contact addresses were logged.

There remains one ESearch call and, when IDs exist, one EFetch call containing the returned IDs. The production PubMed cap remains 100; the direct adapter defaults remain 200 results and a 14-day lookback. Pagination remains deferred to Phase 3.2C. The adapter request count still excludes internal Biopython retries.

## Date semantics and limitations

NCBI's ESearch interface documents datetype as the date field for limiting a search, pdat as publication date, and mindate/maxdate as the date-range parameters. This implementation supplies both bounds at full calendar-date precision using YYYY/MM/DD. Reference: [NCBI E-utilities ESearch parameters](https://www.ncbi.nlm.nih.gov/books/NBK25499/#chapter4.ESearch). Biopython's installed Entrez.esearch documentation points to that reference and forwards supplied keyword arguments. Publication-date search context is described in the [PubMed User Guide](https://pubmed.ncbi.nlm.nih.gov/help/#publication-date-dp). These documentation links were not fetched during this offline stage, and no current server behavior was experimentally verified.

The provider search date and local eligibility date are distinct:

| Stage | Date used | Precision and role |
| --- | --- | --- |
| ESearch candidate restriction | PubMed's indexed publication-date field selected by pdat | Inclusive calendar-date range. The index can reflect publication information such as print/electronic dates or partially specified dates; it is not a guarantee that the first journal PubDate element will match the requested interval. |
| Adapter eligibility | Existing first `.//PubDate` from the EFetch article, ordinarily the journal issue PubDate | Requires complete year/month/day; accepted full dates retain the existing midnight-UTC convention. Missing, malformed or partial dates fail closed. |
| Final local gate | Existing inclusive `[window.start, window.end]` timestamp comparison | Compares the extracted/normalized journal date against exact UTC timestamps. A provider hit remains ineligible if that journal date fails the gate. |

No electronic ArticleDate, DateRevised, Entrez/indexing date or PubMed history date replaces journal PubDate. No missing day is inferred. Normalized paper fields, publication_date_original, updated_original and published_original are preserved.

Examples verified with deterministic mocks:

| Reference / scenario | ESearch bounds | Local outcome |
| --- | --- | --- |
| End `2026-04-07T00:00:00Z`, seven days | 2026/03/31 through 2026/04/07 | Journal dates at March 31 and April 7 midnight are accepted; March 30 and April 8 are rejected. |
| End `2026-04-07T00:30:00+02:00`, seven days | 2026/03/30 through 2026/04/06 | UTC interval is March 30 22:30 through April 6 22:30. March 30 midnight is requested as part of that calendar day but rejected locally as before-window. |
| End `2026-04-07T23:30:00-02:00`, seven days | 2026/04/01 through 2026/04/08 | Bounds follow UTC April 8, rather than the caller's April 7 local date. |
| Zero-day lookback | Same UTC date for both bounds | A date at midnight is eligible only when the exact zero-length window includes that timestamp. A midday zero-length window excludes that day's midnight under the existing policy. |
| Provider returns a candidate with a 2027 journal issue and an April 2026 electronic date | Bounds still restrict pdat to the requested April 2026 interval | Future journal date is rejected as after-window. The mock demonstrates local rejection if such a candidate is returned; it does not emulate PubMed's indexing rules. |
| Missing day, absent date, invalid day or seasonal/range MedlineDate | Same provider calendar bounds | Existing missing/malformed date rejection remains in force, even with in-window alternative dates. |

The coarse server interval can include more of its lower calendar day than the exact local window permits. The local midnight convention expresses existing date precision, not the actual hour of publication. Server indexing and journal XML dates can differ in either direction; the new request is not proof of a complete superset of all locally eligible literature. That requires later approved provider verification and broader candidate evaluation.

## Phase 3.2A diagnostics and compatibility

The acquisition model and diagnostic schema were not edited. Provider totals now describe the date-bounded scientific search; they do not describe the unrestricted scientific query or the count of locally eligible papers. The following remain distinct:

- provider_total: ESearch Count, if available and safely parsed;
- search_returned_records and requested_records: IDs returned and passed to EFetch;
- fetched_records: PubmedArticle elements from the fetched XML;
- parsed_records: normalized candidates before date eligibility;
- metadata_skips and date_rejections: existing fixed reason counters;
- accepted_records: adapter output after local date eligibility;
- final source paper_count: records after the retriever's existing validation and date recheck.

An explicit Count=0 and empty IdList still produces zero_search_hits with empty health and no EFetch call. A nonzero candidate pool whose journal dates all fail still produces zero_eligible_records with empty health and recorded date rejections. Missing provider totals remain unknown. A provider total above the capped returned count still reports incomplete coverage without changing health. Existing search/fetch failures and incomplete responses retain their failed/partial classifications, safe errors and retry behavior.

An offline comparison supplied identical mocked ESearch/EFetch responses to the saved Phase 3.2A source and the new adapter. **Nine of nine cases produced exactly equal paper lists and complete diagnostics**, including health and acquisition observations: zero hits, valid paper, future journal date, partial date, missing date, metadata skip, incomplete fetch, missing provider total and sanitized search messages. Only the captured ESearch arguments differed. This verifies local compatibility for identical responses; it does not measure the real provider's changed candidate set.

Cache keys, payloads, TTL, healthy-empty caching and stale fallback are unchanged. A fresh cache hit bypasses ESearch, so an existing cached result can delay use of the new request bounds until the normal refresh. No production cache was cleared or rewritten. A later controlled live comparison should use an isolated cache/output directory if fresh request behavior is required.

## Offline verification

Tests use the existing virtual environment, deterministic mocked provider responses and HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1, PYTHONHASHSEED=0. In-process guards block socket connect, connect_ex, create_connection and getaddrinfo. The new test module also installs its own network guard.

| Check | Result |
| --- | --- |
| Focused date-bound, acquisition, source-health, cache, fetcher and downstream compatibility suite | **132 passed in 24.96 s**; recorded network attempts: **0**. |
| Full offline regression suite | **753 passed in 82.93 s**; recorded network attempts: **0**. |
| Phase 3.2A versus Phase 3.2B adapter comparison | **9/9 matched** paper records and complete diagnostic objects for identical mocked responses. |
| Scope verification | Of 130 pre-existing source/test/data/audit files hashed at the start, only pubmed.py and its existing exact-request assertion test changed; the other **128 match**. The new date-bound test module and this report were added. |
| Compilation and scoped diff whitespace check | Passed. |

The focused run includes test_pubmed_date_bounds, test_acquisition_observability, test_source_health_and_dates, test_retrieval_cache, test_fetch_chemrxiv, test_fetchers_and_rendering, test_filter_fallback, test_deduplication, test_pipeline_smoke, test_run_pipeline_helpers and test_precision_gates (all under tests/).

New coverage includes exact lower/upper midnight dates; positive and negative UTC offsets crossing calendar dates; year and leap-day boundaries; zero-day windows; lower-day overinclusion followed by strict rejection; future-dated journal issues; missing/malformed/partial dates despite alternative dates; explicit zero provider hits versus zero eligible papers; unchanged query, result caps and direct defaults; single-page behavior; retained acquisition counters, incomplete coverage and sanitized failed-search health.

## Remaining risks and acceptance recommendation

1. No live improvement in PubMed recall or paper counts is established. The historical 73 after-window and 26 malformed rejections cannot be replayed from original transport bodies because those bodies were not saved.
2. ESearch's indexed publication dates and local journal dates can disagree. Future issue records may still appear, and some locally eligible records could be absent from the bounded provider search. Local rejection remains mandatory.
3. Single-page result caps still permit undercoverage when the bounded query exceeds the cap. Phase 3.2A reports it; Phase 3.2C can address it separately.
4. The existing cache identity does not encode the request policy. Normal refresh behavior is preserved, including temporarily cached empty results and missing historical acquisition observations.
5. The strict local policy still excludes partial publication dates and lower-bound calendar dates whose midnight predates the rolling start. This phase intentionally retains those rules.

Recommendation: accept Phase 3.2B against the requested offline criteria. Focused and full regression checks passed. It adds the requested provider candidate bounds and preserves the tested eligibility and diagnostic contracts. Any claim that the historical PubMed zero has been resolved should wait for a separately approved fresh-provider experiment. No live requests, paid calls, commits or pushes were performed; work stops for review after verification.

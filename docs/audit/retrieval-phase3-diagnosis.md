# Phase 3: Scientific Literature Retrieval Reliability — offline diagnosis

Date: 2026-11-11. Scope: current retrieval production code, existing tests, and saved local artifacts. No production code, tests, scientific summarization components, or configuration were changed. No network requests, inference requests, commits, or pushes were made. Machine-readable findings: [retrieval-phase3-findings.json](retrieval-phase3-findings.json).

## 1. Findings and confidence

**PubMed's recorded zero was caused by local date rejection of returned candidates, not an empty search or a recorded API outage.** The saved report counts 73 `after_window` and 26 `malformed` date rejections, with successful completion, no errors, no cache use, and no record-validation rejections. The request searches without date bounds, sorts by publication date, and examines only one capped ID list. This is a confirmed mechanism for candidate starvation; the number of eligible papers missed in the historical run is unknown.

**ChemRxiv's primary RSS route returned HTTP 403, but the Crossref fallback supplied the 37 records.** The partial-health classification retained the route failure correctly. The cause of the remote server's denial cannot be determined from the saved status alone. There is no evidence that every ChemRxiv route failed.

Confidence labels used below:

- **Artifact-confirmed:** directly present in the saved publication report or matching data.
- **Code-confirmed:** current implementation, also exercised with offline mocks where stated.
- **Inference:** supported by code and artifact shape, but without original transport payloads.
- **Unresolved:** cannot be established offline from available artifacts.

### Provider diagnostic table

| Provider | Saved result | Confirmed explanation | Reliability limits / unresolved questions |
| --- | --- | --- | --- |
| arXiv | 34, `success`; 41 before-window rejections | 75 candidates represented by accepted + date-rejected counts; no errors or cache use | SDK pagination exists, but production cap is 75. No fresh availability check performed. Not the principal subject of this audit. |
| PubMed | 0, `empty`; 99 date rejections | 73 future relative to window; 26 malformed; no search/fetch error recorded | Search has no date bounds or pagination; journal `PubDate` only. Original IDs/XML and ESearch `Count` were not retained. Exact malformed forms, eligible papers beyond the cap, and the potential 100th record cannot be reconstructed. |
| ChemRxiv | 37, `partial`; RSS HTTP 403 | Error stage is `chemrxiv.rss`; accepted records carry Crossref-specific date metadata | Crossref success is strongly identified by record shape and route order. No raw response or explicit successful-route diagnostic. Why RSS denied access, Crossref total size, and unvisited Cambridge availability are unknown. |
| Aggregate | 71, `partial`; 140 date rejections | 34 + 0 + 37; degraded RSS route preserved | Counts describe eligible adapter outputs, not complete provider coverage or scientific relevance. |

## 2. Historical evidence and reproducibility limits

Authoritative local starting point: `docs/publication.json:2-65`, run `8068e0cee89f433a92ca1e1286b48676`, created `2026-11-07T19:21:54.333133+00:00`. Its shared inclusive window was:

```text
2026-10-31T18:57:42.409734+00:00
through 2026-11-07T18:57:42.409734+00:00
```

The current bytes of three snapshots match their manifest SHA-256 values:

| Snapshot | SHA-256 | Records |
| --- | --- | --- |
| `data/raw_papers.json` | `3c0f6a9d1280ebb84fa81b31da2b66c638a54b1241a7194ef2b6346ec3cdd07d` | 71: arXiv 34, ChemRxiv 37 |
| `data/filtered_papers.json` | `ff28d33e1a22acf5189ae9620b5d225d05bff321d5c117ade6feef00fdf7a176` | 48: arXiv 21, ChemRxiv 27 |
| `data/clustered_papers.json` | `74289ac621c2721346dd81d02916b2bc912d37b0352f1d39e4768694be71074f` | 48 |

`data/source_cache/pubmed.json` contains an empty list created `2026-11-07T18:58:03.772155+00:00`, consistent with caching the successful eligible-empty result. The arXiv cache contains 34 records from the same run. The ChemRxiv cache is an older 41-record snapshot from August 29; its naive dates do not establish November eligibility. The November partial result was not cached, consistent with the cache policy. The historical manifest explicitly says `cache_usage: none` for all three sources: stale cache did not cause this run's PubMed zero or supply its ChemRxiv papers.

The available archived evaluation logs are primarily later summarization/extraction/test logs. `fulltext-2026-11-08/log-provenance.json` describes Ollama server logs, not retrieval transport logs. No original PubMed ESearch/EFetch payload or Crossref response was found in the inspected retrieval artifacts. Rejected records are not persisted by the adapters. Accordingly, this is a diagnosis from the historical health report plus current code, not a byte-for-byte replay of the historical provider responses. Current retrieval files have no working-tree diff against Git; this does not independently prove the exact historical runtime revision/configuration.

## 3. Pipeline map

```mermaid
flowchart TD
    S[PipelineSettings / LITERATURE_DAYS_BACK] --> W[One shared UTC PublicationWindow]
    W --> C{Source cache fresh?}
    C -->|yes| V[PaperRecord validation]
    C -->|no| P[PubMed ESearch: query, pub-date sort, capped IDs]
    P --> F[EFetch XML: metadata and journal PubDate]
    F --> D[Adapter publication-window gate]
    C -->|no| R[ChemRxiv primary RSS]
    R -->|error or no eligible papers| X[Crossref prefix and date filter, first 200 items]
    X -->|error or no eligible papers| B[Cambridge RSS, identity heuristic]
    R --> G[Metadata and lexical topic gates]
    X --> G
    B --> G
    G --> D
    D --> V
    V --> D2[Reapply current publication window]
    D2 --> H[SourceResult and aggregate health report]
    H --> K[Exact-URL archive seen/new split]
    K --> RAW[raw_papers snapshot: already normalized and date-filtered]
    RAW --> T[Semantic, lexical, topic and precision filtering]
    T --> FIL[filtered_papers, then clustering and downstream digest]
    H --> LOG[Structured stdout logs / PipelineRunResult.retrieval]
    FIL --> MAN[Successful publication manifest carries retrieval report]
```

On an adapter failure, the retriever retries the entire source up to two attempts by default; after exhaustion it may use stale cache, still subject to the current window. The diagram abbreviates that branch and arXiv's existing SDK route. Fallback routes are sequential alternatives, not a union: the first nonempty ChemRxiv route ends acquisition, even if partial. An all-source failure halts before snapshots/publication.

### Code ownership and normalization

| Responsibility | Location and behavior |
| --- | --- |
| Runtime wiring | `src/run_pipeline.py:91-139`; `src/digest_core/models.py:20-31`; `src/digest_core/config.py:44`. Pipeline defaults: seven-day window, PubMed cap 100, arXiv cap 75, source TTL 24 hours, two outer attempts. Direct PubMed function defaults differ: 14 days / 200 IDs. |
| PubMed query | `src/triage/taxonomy.py:599-639,710-725`; `src/sources/pubmed.py:14`. Import-time `QUERY` is `(direct terms) OR ((method terms) AND (molecular context))`, with quoted `[Title/Abstract]` clauses. |
| PubMed requests | `src/sources/pubmed.py:50-79`. Biopython Entrez ESearch then one EFetch for joined IDs, XML mode. No `mindate`, `maxdate`, `datetype`, `retstart`, history or paging loop; `Count`, query translation and warning/error lists are not inspected. No adapter-specific timeout is supplied. |
| PubMed metadata | `src/sources/pubmed.py:18-47,83-112`. Title preserves inline XML text, abstracts join labeled parts. PMID yields canonical PubMed URL; DOI/PMCID retained. Complete journal `PubDate` becomes date-only ISO; incomplete parts/MedlineDate fall through to strict shared parsing. `DateRevised` remains metadata. Authors are not extracted (model default `[]`). Electronic `ArticleDate` and PubMed history dates are not used for eligibility. |
| ChemRxiv transports | `src/sources/chemrxiv.py:14-79,225-244`. Primary `https://chemrxiv.org/engage/chemrxiv/rss`, then `https://api.crossref.org/works`, then `https://www.cambridge.org/engage/rss/coe`. Requests use 30-second timeouts, `raise_for_status`, sessions with `trust_env=False`. Existing browser-like RSS UA and placeholder Crossref contact are configuration concerns; neither is a demonstrated cause of this 403. No new access workaround is recommended. |
| Crossref request | `src/sources/chemrxiv.py:64-79`. `filter=from-pub-date:YYYY-MM-DD,until-pub-date:YYYY-MM-DD,prefix:10.26434`, `rows=200`. No cursor/offset, explicit sorting, server-side topic query, or total-results accounting. Bounded date request followed by exact local time gate. |
| ChemRxiv metadata/gates | `src/sources/chemrxiv.py:100-222`. Feed title/summary HTML stripped; required title/summary/link, keyword gate; Cambridge additionally uses a permissive identity heuristic. Crossref joins title list, strips abstract HTML, uses title as abstract when absent, chooses primary resource URL or DOI URL. Complete `published.date-parts` required; `posted` preserved separately. DOI, type, authors, route identity and explicit abstract-availability flag are not retained. Crossref title HTML is not stripped (saved `<b>Spontaneous...` title illustrates it). |
| Shared dates | `src/sources/dates.py:8-57`. Aware ISO/RFC dates normalized to UTC; date-only means midnight UTC. Inclusive rolling window; missing, malformed, ambiguous timezone, old and future dates excluded. Publication updates do not rescue records. Lower calendar boundary at midnight can fall before an afternoon rolling-window start. |
| Record boundary / cache | `src/sources/retrieval.py:59-122`; `src/digest_core/models.py:52-83`; `src/digest_core/cache.py:19-65`. Pydantic validates title/source/HTTP URL and normalizes strings; extra metadata survives. Window reapplied even for cache. Invalid-record counts reported. Healthy complete results, including empty lists, cached; partial results not cached. Cache keys contain only provider name, not query/date policy/limits/window. |
| Deduplication | `src/pipeline/deduplication.py:18-48`; `src/pipeline/research_pipeline.py:156-168`. Exact URL membership in published-paper archive; no within-batch, canonical DOI, version, or cross-provider deduplication. If some new papers exist, seen ones are omitted; if none exist, default rebuilds from seen. Only published selections are marked seen. Raw historical batch has zero duplicate URL strings; that does not prove zero duplicate studies. |
| Topic/relevance filtering | `src/triage/taxonomy.py:227-300,696-704`; `src/triage/filtering.py:64-170`; `src/triage/topics.py:12-69`. ChemRxiv lexical gate happens before retrieval count. Shared later gate combines embeddings, title/abstract field signals, topic hits, negatives and precision rules. Weighted score: `0.24*semantic + 0.034*positive + 0.068*topic_total - 0.020*negative`; strict threshold 0.23. If strict output is empty, progressively looser fallback can keep up to 12, ultimately dropping most gates except `clearly_irrelevant`. Not invoked to explain the historical PubMed zero. |
| Health / persistence | `src/sources/outcomes.py:5-58`; `src/sources/retrieval.py:41-56`; `src/digest_core/logging.py:14-45`; `src/pipeline/research_pipeline.py:61-65,139-143`; `src/web/publishing.py:168-185`. Health distinguishes empty/failed/partial/cached, logs stage/type/status without exception text, tracks date and boundary rejections. Successful publication persists report in `docs/publication.json`. Nonpublishing runs rely on return values/stdout; no independent durable retrieval-attempt manifest. |

Biopython 1.86's installed `Bio/Entrez/__init__.py:605-660` adds its own rate limiting and retries (`max_tries=3`, `sleep_between_tries=15` at lines 143-144). Thus two outer attempts do not imply two HTTP requests. `urlopen(request)` has no explicit timeout there either; actual ambient socket behavior is not established by this audit. Feed/Crossref partial results do not trigger an outer retry merely because they contain errors.

### Where records disappear or attribution becomes incomplete

1. PubMed silently skips missing title, abstract or PMID before date counting (`pubmed.py:86-92`). Its returned-PMID completeness check is separate from usable metadata, so complete EFetch can yield few usable records. The report's 99 cannot establish why it is not 100: `retmax` is a maximum, and a metadata skip is another possibility.
2. PubMed may retrieve only the first capped page of a much larger query; ignored `Count` means truncation is not reported. Unsupported PubMed document types outside `PubmedArticle` are not normalized.
3. ChemRxiv feed missing fields, lexical mismatch and Cambridge identity rejection disappear without per-reason counts (`chemrxiv.py:151-158`). Crossref missing title, domain mismatch and missing resource URL do likewise (`191-210`). Title-as-abstract is not flagged as sparse metadata.
4. Both adapters discard date-ineligible payloads; health counts survive, exact IDs/date fields do not. The Pydantic boundary counts rejection but not specific field reasons or record identity.
5. Fresh cache bypasses requests and loses original route/rejection diagnostics because only accepted lists are serialized. Query/limit/lookback changes can reuse incompatible coverage for up to TTL expiry. Empty cache can suppress fresh discovery for 24 hours.
6. URL-only archive handling silently skips missing URLs and does not merge within-run duplicates. Downstream relevance-filter diagnostics are attached only to retained candidates in published snapshots; rejected-candidate scores/reasons are not persisted. Aggregate filter input/output counts alone cannot explain each exclusion.
7. `error_diagnostic` reads `error.response.status_code`, which covers Requests HTTP errors but not urllib `HTTPError.code` from Entrez. Offline reproduction confirms a PubMed HTTP 429 becomes just `{stage, error_type}`. This is a diagnostic gap, not the explanation of this error-free historical zero.
8. `_is_block_page` exists but is unused. Invalid HTML generally becomes `ValueError` through feed version validation; a saved 403 occurs earlier at `raise_for_status`. No body was retained to identify a challenge vendor or policy.

## 4. Root-cause analysis

### PubMed

Artifact-confirmed immediate cause: all 99 candidates represented in date diagnostics were excluded by the publication-window gate; 73 were after the window and 26 could not be parsed. There were no retained candidates, so neither downstream topic filtering, deduplication, renderer behavior nor record-boundary validation caused this zero. Date-only normalization cannot itself turn a genuinely earlier full calendar date into a later calendar date, but the chosen source date can differ from first electronic availability.

Code-confirmed structural cause of avoidable recall loss: ESearch applies no window restriction, sorts by publication date, caps at 100 in production, and never requests later IDs. Future journal issue dates can occupy that page and then be excluded locally. **We cannot prove from this archive that qualifying studies existed beyond the page, or that all 73 dates were legitimate future issue dates rather than another metadata problem.** Those are plausible explanations requiring the missing payloads.

Code-confirmed date policy: `_extract_publication_date` uses the first `.//PubDate` and requires year/month/day, accepting numeric or three-letter English month names. It ignores a valid electronic `ArticleDate` even if the journal issue is future-dated. Missing days, month-only dates, seasons/ranges and unrecognized month forms fail closed. Partial date rejection is intentional under current documented policy; replacing unknown days with today/day 1 would invent precision. Whether to prioritize an explicit electronic publication date is a separate policy decision, not a parser typo to fix implicitly.

Unknowns: ESearch total, warnings/translation, requested/returned PMID counts, the exact malformed 26 date forms, presence of electronic dates, extent of indexing lag, and number of eligible records beyond cap. We should not describe the query as yielding zero hits or promise a nonzero result after date-bounding it.

### ChemRxiv

Artifact-confirmed: HTTP 403 at `chemrxiv.rss`, whose configured URL is `https://chemrxiv.org/engage/chemrxiv/rss`. The route caught the exception, kept a sanitized error, and continued. All 37 historical records have `publication_date_original` in Crossref `date-parts` shape and `posted_original` metadata, identifying `_parse_crossref_entries`; primary feed parsing does not create those fields. In current route order a nonempty Crossref result returns before Cambridge. No Cambridge failure is recorded. This is a strong code/artifact inference of fallback origin, rather than an explicitly stored successful-route field.

Handling was operationally correct: data survived, source and aggregate remained partial, and failed primary access was not silently reported healthy. No page scraping or authentication bypass is involved. The current route strategy still risks undercounting: first 200 Crossref works only, unreported truncation, no union with Cambridge when Crossref yields any usable papers, and metadata/topic exclusions before health accounting. Prefix membership and Cambridge's chemistry heuristic are not substitutes for independently verified provider identity.

Unresolved: exact reason for denial (server access policy, transient denial, challenge, headers, region or other cause), current route availability, total Crossref matches, whether updates/version dates match the intended publication policy, and potential additional records from other routes. Do not change user agents, proxies, authentication or endpoints based solely on this 403.

## 5. Retrieval-quality assessment

Queries cover the requested domains broadly, but coverage is uneven and precision is permissive. PubMed's direct block does **not** require an AI/computational modifier for every term. ChemRxiv has no server-side topic query: it filters a feed or a date/prefix Crossref slice locally.

| Scientific area | Existing coverage | Gap / precision risk |
| --- | --- | --- |
| Computational discovery / molecular design | `drug discovery`, computer-aided design, docking, molecular design | Generic drug discovery admits experimental/clinical work; broad molecular design admits non-drug materials. |
| Cheminformatics / QSAR / properties | Cheminformatics, QSAR, ADMET/DMPK | PubMed lacks direct `QSPR`, `molecular property prediction`, `bioactivity prediction`, unlike the ChemRxiv keyword set. Solubility-only wording may be missed without another listed term. |
| Active learning / uncertainty | Explicit method terms AND molecular context | `calibration` + `chemical`/`molecule` is very broad. ChemRxiv uses substring matching; `molecule` also matches `biomolecules`. Generic assay calibration can pass without uncertainty methodology. |
| Generative design | Generative chemistry, molecular generation/design, de novo molecular design; generative/diffusion models + context | Terminology such as molecule generation, inverse design or de novo drug design is uneven; unconstrained materials inverse design can pass. |
| Structure-based discovery | Virtual screening, docking, affinity, protein-ligand, fragment-based design | PubMed omits the direct phrase `structure-based drug design`, also ligand-based design, pharmacophore and pose-prediction phrases present in ChemRxiv's gate. Alternate spellings/hyphenation are not normalized locally. |
| Molecular ML / foundation models | Molecular ML, GNN/transformer, molecular/chemical language model, foundation model + context | Broad chemical context admits materials and general chemistry models; no direct proof of drug applicability. |

Offline literal-term probes found `Molecular property prediction`, `QSPR for aqueous solubility prediction`, and `Structure-based drug design` lack a PubMed query branch when no other listed wording occurs, while all pass the current ChemRxiv gate. These are term-list diagnostics, **not an emulator of PubMed phrase mapping, morphology or actual search recall**. All gates also accept illustrative `Drug discovery in traditional medicine`, `Molecular dynamics of battery electrolytes`, and `Calibration of chemical assays`; later filtering is expected to do additional precision work.

Historical evidence shows that the precision concern extends beyond raw retrieval:

- Of 37 ChemRxiv papers, 27 survive into the hash-matched filtered snapshot (arXiv: 21/34). These are retention counts, not measured precision/recall.
- `chemrxiv.15005781/v3`, **Dynamic vacancy redistribution ... Pd nanoparticle coalescence ... CeO2**, describes catalyst sintering, ML interatomic potentials and molecular dynamics. Retained as Uncertainty Quantification with relevance 0.775082, negative score 12 and topic-total 9. The `clearly_irrelevant` condition requires zero topic hits, so negative terms alone do not reject it.
- `chemrxiv.15011463/v1`, **Mimetic tissue models ... MALDI-MSI**, describes lipid quantitation using isotope standards and calibration; no molecular predictive uncertainty method is established in its abstract. Retained as Uncertainty Quantification with relevance 0.445681. `calibration` plus `biomolecules` satisfies permissive lexical gates.
- `chemrxiv.15011431/v1`, **... inverse design of nanofiltration membranes ...**, describes magnesium recovery from desalination brine. Retained as Generative Chemistry & Molecular Design with relevance 0.652194. This is a transfer-method/scope decision, not directly drug-discovery evidence.
- Positive controls are present: **Active Learning for Fragment-Based Kinase Inhibitor Discovery using Docking** (`chemrxiv.15011770/v1`) and **AqSol-Blend ... Aqueous Solubility Prediction** (`chemrxiv.15011460/v1`) are retained and substantively relevant.

These examples justify a labeled precision benchmark and narrow context improvements; they do not justify globally excluding chemistry, molecular dynamics, polymers or calibration, which could remove relevant methods. No corpus-wide precision estimate or retrieval recall estimate is supportable without expert labels and a reference candidate pool. No filtering or scoring was rerun with a different embedding backend to overwrite the historical results.

## 6. Offline verification performed

Existing relevant test files were inspected and run under `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `PYTHONHASHSEED=0`, with in-process guards on `socket.socket.connect`, `connect_ex`, `socket.create_connection` and `getaddrinfo`. **78 passed across two disjoint runs (76 in 13.07 seconds; two precision-gate tests in 8.25 seconds); network-guard attempts: 0 in both runs.**

Files: `test_source_health_and_dates.py`, `test_retrieval_cache.py`, `test_fetch_chemrxiv.py`, `test_fetchers_and_rendering.py`, `test_filter_fallback.py`, `test_deduplication.py`, `test_pipeline_smoke.py`, `test_run_pipeline_helpers.py`, `test_precision_gates.py` (all under `tests/`). The mixed fetch/render test file also checks downstream compatibility; passing these fixtures does not prove scientific retrieval completeness. No tests were added or changed in this read-only stage.

Additional disposable in-memory mock probes, with networking blocked:

1. Mock ESearch `Count=1000`, 99 IDs; EFetch contains 73 complete future dates and 26 month-only dates. Actual production adapter returns `empty`, `completed=true`, no errors, and exactly `{after_window:73, malformed:26}`; one ESearch and one EFetch. Captured ESearch argument names are only `db, retmax, sort, term`. **Synthetic reproduction of the failure mechanism/histogram, not reconstruction of the lost historical XML.**
2. Mock future journal `PubDate` plus in-window electronic `ArticleDate`: rejected `after_window`. Confirms current date-source preference independently of network behavior.
3. `error_diagnostic('pubmed.search', urllib.error.HTTPError(...,429,...))`: HTTP status omitted. Confirms transport-specific diagnostic gap.
4. Mock primary feed exception + one valid Crossref work: one accepted record, `partial`, primary-route error retained; Crossref called once. Confirms fallback isolation. Existing tests separately cover a blocked-HTML feed, all routes failing, successful-empty routes, and malformed feeds retaining usable entries.

## 7. Proposed minimal implementation sequence (not implemented)

Each step should be reviewed independently and keep list-compatible adapters, current publication-window policy and scientific summarization untouched.

| Priority / step | Concrete change | Expected benefit | Risks / required regression tests |
| --- | --- | --- | --- |
| P1 / 1: observe acquisition | Add additive, sanitized per-route counts: requested IDs/items, provider total, parsed records, skips by reason, date histogram, successful route, cap reached/coverage incomplete. Retain bounded PMID/DOI + original date fields for rejected-date diagnosis in an opt-in local audit artifact; save health for nonpublishing runs. Preserve existing outcomes, including eligible-empty. | Distinguishes zero hits from zero eligible, truncation from complete coverage, and fallback from primary. | Privacy/storage/schema compatibility; do not log emails, keys, raw exception text or unrestricted bodies. Tests: zero-ID vs date-empty, metadata skips, ESearch warnings/error lists, missing totals, bozo feed, partial route, caps, safe identifiers, no-publication manifest, no secrets. |
| P1 / 2: date-bound PubMed candidate search | Keep scientific term query unchanged; add explicit publication-date request bounds derived from the shared window, then retain exact local gate. Use existing Entrez, not another endpoint. Inspect/document ESearch date semantics before live validation in a later authorized stage. | Stops future-dated issue records outside the calendar window occupying the candidate budget; should improve relevance of fetched IDs without accepting unknown dates. | Server date indexing may differ from chosen XML date, and calendar bounds differ from rolling timestamps. Tests: captured parameters, boundaries/timezones, future crowding, valid empty search, exact postfilter retained. Do not promise nonzero output. |
| P1 / 3: bounded pagination and truncation | Page ESearch with `retstart` and validated `Count`, batch EFetch, maintain explicit total-record/request cap and dedup IDs. Add Crossref cursor pagination with total/cap reporting after validating documented API semantics; keep local date/domain gates. Keep overall budgets configured and finite. | Prevents silently treating a first page as the whole candidate pool. | More requests/latency, duplicates, malformed pages, rate limits and partial later-page failure. Tests: two pages, duplicate IDs, empty/repeated page stop, cap, missing Count, interrupted EFetch/Crossref page retaining usable records with degraded coverage. `completed` acquisition need not imply scientific exhaustiveness. |
| P2 / 4: make PubMed date provenance explicit | Evaluate explicit electronic publication dates versus journal issue dates, preserving both and date source/precision. Approve a documented preference before changing eligibility. Retain partial dates as unknown/ambiguous; do not invent missing days or use revised/indexed dates as publication without a policy decision. | Can recover electronically available papers with future issue dates if policy permits. | Historical behavior and tests intentionally reject partial dates. Tests: conflicting electronic/print dates, future print/in-window electronic, absent electronic, multiple date fields, month names, seasons, malformed dates, updates never rescue old papers. This is separate from date-bounding the existing policy. |
| P2 / 5: cache and transport diagnostics | Fingerprint query, parsing/date-policy version, result limits and coverage-affecting window configuration in cache identity; make cache scope/coverage explicit. Recognize urllib `.code` as well as Requests status; configure finite timeout/retry limits using existing transports. Do not retry permanent 403 indefinitely. | Prevents incompatible cached emptiness and makes PubMed 429/5xx distinguishable. | Cache migration, freshness/request volume, compounded SDK/outer retries. Tests: changed query/lookback/cap cannot reuse insufficient coverage, unchanged compatible hit, expired/stale paths, cached empty, urllib 429/403/500, timeout, sanitized errors, bounded attempts. |
| P2 / 6: harden existing ChemRxiv fallback | Retain RSS failure visibility and Crossref fallback. Verify existing route documentation and prefix/provider identity before deciding whether to prioritize Crossref. Persist route and DOI; flag title-only abstracts; strip title markup; replace Cambridge heuristic identity with explicit supported provider evidence or honestly label it unresolved. | Stronger provenance and predictable metadata; no need to treat 403 as universal outage. | Prefix identity/abstract completeness and feed structure can vary. Tests: primary 403 + Crossref success (Cambridge not called), primary empty, Crossref zero, all failures, title-only work, non-ChemRxiv Cambridge entry, DOI/resource URL, HTML title, invalid dates. No scraping or header/auth workaround. |
| P3 / 7: measured query/precision tuning | Align a small set of PubMed property-prediction/structure-based terms with existing domain vocabulary. Benchmark before adding broad synonyms or removing broad terms. Strengthen generic calibration/materials context only against labeled controls. | Improves explicit topic coverage while reducing demonstrated noise. | Relevant cross-domain methods could be lost; phrase expansion can flood the capped query. Tests: all six domains, property/QSPR-only and structure-based-only positives, clinical-only/materials/assay-calibration negatives, transfer-method exceptions, strict-empty fallback cannot silently undo intended precision safeguards. |
| P3 / 8: identity-aware dedup | Normalize DOI/PMID and canonical URLs, dedup within batch and across sources while retaining provider provenance/version relationships; explicitly decide whether revisions are new literature. | Prevents duplicate studies consuming digest capacity. | False merges, versions versus distinct studies; tests: DOI URL vs publisher/PubMed URL, shared titles with different DOI, no-DOI exact URL, same-batch duplicate, versioned preprints, archive/rebuild compatibility. No current duplicate-study count is asserted. |

First implementation recommendation: **add acquisition diagnostics and date-bound the PubMed request in separate small changes**, preserving the strict local gate. Then implement bounded pagination and compatible cache identity. Do not loosen the date parser merely to turn zero into a positive count. ChemRxiv needs visibility and completeness improvements more urgently than a speculative replacement for a fallback that already worked.

## 8. Proposed offline benchmark and unresolved questions

Freeze the hash-matched November normalized snapshots and health manifest as baseline inputs. Add small hand-authored transport fixtures for PubMed ESearch/EFetch and Crossref/RSS, clearly labeled synthetic; do not pretend that they are recovered historical responses. Replay through adapters with fixed November reference time, temporary cache/archive/output directories and socket guards. Never run `run_pipeline.main()` against production paths for this benchmark.

Benchmark partitions:

1. Acquisition/date mechanics: zero hits, future crowding, month-only/season dates, in-window electronic/future print, multiple pages, metadata omissions, errors, repeated pages and caps.
2. ChemRxiv route isolation: primary 403 with Crossref success, all-failed versus all-empty, partial feeds, sparse abstracts, provider identity and repeated DOI versions.
3. Scientific quality: human-labeled positive, negative and transfer-method examples across all six requested domains, including the retained noisy November examples and positive AL/QSAR controls. Hold the embedding backend/configuration constant; fix the hash seed if the hashed fallback is used.

Report by source and topic: candidate counts, eligible counts, exact rejection reasons, unique study IDs, recall on labeled fixture positives, precision on labeled candidates, cap/truncation status, request count, cache behavior and health classification. Separate transport-fixture recall from population recall. Acceptance should require no new unsupported date inference, no silent truncation, bounded requests, preserved fallback/error semantics and no regression on labeled molecular-method positives; set precision/recall numerical targets after labels are reviewed.

Open questions for review or a later explicitly authorized network stage:

- Which publication event should define recency: electronic publication, print issue or earliest explicit publication? How should preprint revisions be handled? Do not conflate indexing or update time with first publication.
- Can the original PubMed response/console log be recovered elsewhere? Without it, the exact 26 malformed values and eligible remainder are unknowable.
- What do current official provider documentation and controlled responses establish about ESearch date semantics, Crossref pagination/prefix identity, and supported ChemRxiv feeds? No availability/documentation request was made during this offline stage.
- Should domain scope include transferable materials/analytical chemistry methods, and under what evidence of drug-discovery relevance?
- What bounded request/record budget and cache coverage policy are acceptable for future implementation?

Only the two requested audit deliverables were created. Implementation and live verification await review.

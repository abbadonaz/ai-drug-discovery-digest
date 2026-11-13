# Phase 3.2D: Retrieval Cache Compatibility and Transport Reliability

Date: 2026-11-12. Status: implemented and verified offline; awaiting review. References: [diagnosis](retrieval-phase3-diagnosis.md), [3.2A observability](retrieval-phase3-observability.md), [3.2B date bounds](retrieval-phase3-pubmed-date-bounds.md), [3.2C pagination](retrieval-phase3-pubmed-pagination.md).

## Result and scope

Fresh and stale source-cache reads now require a deterministic compatibility signature. Provider-name-only entries can no longer satisfy a different retrieval configuration. Legacy unsigned entries are safe misses. Fresh compatible empty snapshots remain valid cache hits, and expired compatible records can still supply degraded stale fallback after a failed live fetch.

Shared HTTP diagnostics now support both Requests response.status_code and urllib HTTPError.code. The coordinator avoids retrying permanent client errors or failures already retried by the provider SDK. Existing retries have explicit bounded attempts and waits; no additional retry framework was introduced.

Scientific queries, source fallback order, publication-date precedence, normalized paper records, filtering, ranking, summarization, evidence selection and citation rendering were not changed. PubMed's Phase 3.2C pagination/acquisition function is unchanged. No live network requests, paid calls, commits or pushes were made.

## Changed files

| File | Change |
| --- | --- |
| `src/sources/cache_policy.py` (new) | Typed compatibility policy, canonical SHA-256 signature and production provider profiles. |
| `src/digest_core/cache.py` | Signed reads/writes, legacy/mismatch misses, future-timestamp rejection, and bounded existing retry helper with an optional retry predicate. |
| `src/sources/retrieval.py` | Optional PaperSource cache policy and SDK retry ownership; matching signature on fresh/stale/write paths; retry decisions without changing SourceResult health logic. |
| `src/sources/outcomes.py` | Shared bounded Requests/urllib numeric HTTP-status extraction, retaining safe stage/type diagnostics. |
| `src/sources/pubmed.py` | Existing PubMed error helper delegates to the shared sanitizer; pagination, parsing and date functions are unchanged. |
| `src/run_pipeline.py` | Wire explicit cache profiles and actual SDK-owned exception types for the three production sources. |
| `tests/test_cache_transport.py` (new) | 65 offline cases for compatibility, migration, empty/stale/partial records, HTTP diagnostics, retry budgets and production wiring. |
| `tests/test_retrieval_cache.py`, `tests/test_source_health_and_dates.py` | Cache fixtures now supply explicit signatures/profiles while retaining their validation, date and stale-fallback assertions. |
| `tests/test_acquisition_observability.py` | Cache fixtures migrated; payload assertion includes the signature. The 12-observation trace-bound test is retained independently of the newly bounded outer retry count. |
| `tests/test_pubmed_pagination.py` | Partial-result cache test supplies a policy, ensuring it tests the real signed write path rather than disabled caching. |
| `docs/audit/retrieval-phase3-cache-transport.md` (new) | This report. |

Earlier working-tree changes were preserved. Production paper snapshots, historical audit reports and existing source-cache files were not rewritten or deleted.

## Coverage settings identified

The old JsonSourceCache stored created_at and an already normalized/date-filtered paper list under a provider-name filename. The retriever cached successful empty lists as well as nonempty complete/error-free source results. Fresh reads bypassed provider acquisition; stale reads were used after exhausted live failures. Every cached record was still checked against the current publication window, but that could only remove records: it could not restore candidates lost under an earlier query, cap or window.

The new profiles capture the following coverage inputs:

| Input | Signature content |
| --- | --- |
| Provider identity | Explicit provider namespace and configured source name. |
| Scientific query | Active PubMed/arXiv QUERY string, without modifying it. ChemRxiv fingerprints the actual fetch/method/molecular-context/coarse-chemistry/sparse-Crossref term lists used by its gates. |
| Record cap | Pipeline PubMed cap (100) or arXiv cap (75). ChemRxiv's Crossref row limit (200) is represented in acquisition settings; it has no single public overall cap. |
| Window/lookback | days_back, window-policy version and exact UTC window_start/window_end. |
| Publication policy | Explicit strict-publication-UTC policy version, plus provider-specific date-source/precision description. |
| PubMed acquisition | Offset-pagination version, batch size, 10,000 accessible-result ceiling, sort, pdat and inclusive UTC calendar bounds policy. |
| arXiv acquisition | Submitted-date acquisition version, page size, sort and publication-date source. |
| ChemRxiv acquisition | First-nonempty-route version, ordered route URLs, Crossref rows/prefix and publication-only date behavior. |

Canonical JSON uses sorted mapping keys, fixed separators, ASCII escaping and no NaN values. SHA-256 produces a 64-character lowercase hexadecimal signature. List ordering and query contents remain significant. Equivalent reference timestamps expressed in different timezone offsets produce the same normalized UTC window/signature.

Only the digest is persisted, rather than query text, provider policy bodies, contact information or credentials. Example cache schema:

```json
{
  "created_at": "2026-11-12T12:00:00+00:00",
  "value": [],
  "compatibility_signature": "<64 lowercase hexadecimal characters>"
}
```

This is a schematic payload, not an actual run timestamp or signature. Paper dictionaries contain no cache fields.

### Exact-window compatibility decision

The signature includes **exact UTC endpoints**, not just a lookback duration or calendar bucket. The cache stores locally eligible papers, not the full raw candidate pool; re-filtering that list cannot prove coverage for a shifted or expanded window. Any endpoint change therefore causes a safe miss. Different historical reference times cannot reuse an empty cache merely because both requests used seven days.

This deliberately prioritizes coverage safety over cache reuse. **Ordinary calls that capture a new rolling “now” will generally miss the prior cache, even within TTL.** Repeated requests for the same fixed window can hit it. No bucketing, interval-containment inference, or raw-response cache was introduced. Broader rolling-window reuse would need a separately reviewed coverage/snapshot policy and possibly retention of additional provider candidates.

## Fresh, stale and legacy rules

| Entry/request | Behavior |
| --- | --- |
| Signature matches, valid timestamp/list, within configured TTL | Fresh cache hit; nonempty and empty values both work. Cache timestamp is not refreshed by a read. |
| Matching signature but expired | Live acquisition first. A healthy live result can replace it. |
| Matching expired entry after failed live acquisition | Eligible nonempty stale records can survive, with existing stale cache metadata, completed=false and degraded aggregate health. Timestamp/payload are preserved. |
| Matching stale empty list or records all excluded by date | Cannot establish fresh emptiness or hide the live failure; final outcome remains failed. Existing stale metadata may still describe the attempted fallback. |
| Query, cap, lookback, window, date version, provider identity or acquisition mismatch | Miss for both fresh and stale reads. No fallback to an incompatible configuration. |
| Missing, malformed or unsigned compatibility signature | Safe miss; no inference or migration from provider name. |
| Missing explicit PaperSource cache policy | Source fetch still works, but cache reads and writes are disabled. No automatic guess from function/lambda identity. |
| Malformed timestamp/non-list payload/future timestamp | Safe miss on both paths. A future clock value cannot make an empty snapshot appear perpetually fresh. |
| Live partial response or invalid-record diagnostic | Usable papers remain available, but the result is not written as a healthy cache snapshot. A prior snapshot is not overwritten. |

TTL remains the existing configured value (production default: 24 hours). Stale data has no new maximum age; signature and publication eligibility checks are mandatory. A compatible fresh empty result still represents the outcome of a bounded acquisition snapshot, not proof that no relevant paper exists anywhere in the provider.

Healthy acquisitions truncated by their configured cap can still be cached, as before. Their signature records that cap/acquisition policy, preventing them from satisfying a later larger cap. This phase does not reinterpret SourceResult.completed as exhaustive scientific coverage.

Legacy files are not removed. A healthy subsequent acquisition can replace the provider's file with a signed snapshot. Failed/partial acquisition leaves the existing bytes intact. The cache still holds one current snapshot per provider key; alternating configurations can replace each other's file and cause misses, but cannot incorrectly hit each other's entries.

### Public interface migration

- PaperSource retains its original positional fields and gains optional cache_policy and sdk_retry_error_types fields. Callers without a policy continue retrieving papers without caching.
- JsonSourceCache.get/get_stale/set retain positional key/value/TTL arguments and accept a keyword-only compatibility_signature. Reads without a valid expected signature return None. Old unsigned writes remain callable but produce entries the retriever will not trust.
- CacheEntry and normalized paper formats are unchanged. Existing list-compatible SourceResult, cache_usage, timestamps, errors and acquisition observations retain their interfaces.
- Production profile construction occurs when building the pipeline. Callers changing active coverage configuration should rebuild their profile/source. Maintainers must bump explicit date/acquisition versions for semantic changes not represented directly by the profile fields, such as a new parser/date precedence rule.

## HTTP diagnostics and retry ownership

error_diagnostic keeps only a fixed stage supplied by code, exception class name and a valid integer HTTP status in 100–599. Requests status_code is preferred when valid; urllib .code is the fallback. Boolean, malformed and out-of-range status values are excluded. Exception messages, request URLs, response bodies, headers, email addresses and API keys are not copied into diagnostics.

PubMed's earlier local urllib handling now delegates to this shared implementation, preserving its 429/5xx information. All adapters using the shared sanitizer benefit without changing their request/fallback order.

The coordinator's retry decision distinguishes actual SDK ownership:

| Source | Existing internal behavior | Outer retry decision |
| --- | --- | --- |
| PubMed / Biopython 1.86 | max_tries defaults to 3. _open retries HTTP 429/5xx and URLError. Non-429 4xx normally raise immediately. | Exhausted HTTPError/URLError is not replayed by the outer loop. HTTP 408 may use outer recovery. Post-open read timeouts and nontransport incomplete/parse failures can use the bounded outer budget. |
| arXiv SDK | Existing client num_retries=3 (up to 4 attempts), with the configured 5-second delay. Its retry loop handles HTTPError, UnexpectedEmptyPageError and connection exceptions. | These owned exception types are not multiplied by a whole-source retry. Unsupported read-timeout/nontransport failures can still use the bounded outer budget. |
| ChemRxiv / Requests | Existing route order RSS → Crossref → Cambridge, with 30-second transport timeouts and no new adapter retry layer. | Partial usable fallback output is returned immediately. All-permanent client failures stop without another whole-source cycle. Mixed errors containing a transient/unclassified failure can use the outer budget. |

Permanent 4xx failures, excluding retryable 408/429, do not trigger an outer retry. A recovered attempt keeps earlier sanitized errors, so existing partial/degraded health remains visible. Incomplete adapters without error details remain eligible for the bounded outer retry rather than being assumed permanent.

The SDK declarations are explicit exception-type sets, not a blanket “SDK retries everything” flag. In particular, a read timeout occurring after Entrez._open has not received its connection retries. Existing valid partial responses are never discarded merely to retry a source.

## Retry budgets and measured offline behavior

The existing retry_call helper now validates 1–3 total outer attempts. The default remains two. Invalid budgets fail before fetching rather than being silently clamped. Its base delay must be finite and between zero and five seconds, and each wait is capped at five seconds.

| Outer configuration | Maximum outer waits |
| --- | --- |
| Default two attempts, base delay one second | One wait of one second. |
| Three attempts, base delay one second | Two waits: one and two seconds. |
| Maximum three attempts/base delay five seconds | Two waits of five seconds; at most ten seconds total outer backoff. |
| Permanent or already SDK-exhausted failure | No outer retry wait. |

No SDK defaults or global retry settings were mutated by production code. Existing SDK waits are separate from these outer waits. Inspection and direct mocked tests of installed Biopython show that exhausted URLError uses three HTTP attempts and two 15-second sleeps; its HTTP 429/5xx branch retries three times without that URLError backoff. The coordinator adds no second cycle for those exhausted SDK errors. Tests mock sleeps and urlopen, so no network or actual 15-second wait occurred.

Phase 3.2C's PubMed logical acquisition budgets remain four calls for cap 100 (two searches/two fetches) and eight for direct cap 200. At Biopython's default maximum of three HTTP attempts per utility call, those correspond to upper bounds of 12/24 E-utility attempts within one adapter acquisition. Nontransport failures with no eligible papers may still use the bounded outer budget; healthy SDK recovery is internal and a partial acquisition with papers is not replayed. Externally overriding SDK retry settings changes those SDK-specific bounds; production code leaves the pinned defaults intact.

No hard end-to-end duration bound is claimed. This phase bounds outer attempts/backoff and removes known retry multiplication; it does not replace urllib/arXiv transports or introduce new request-timeout infrastructure. Existing provider/network/read behavior can still dominate elapsed time.

## Offline verification

All tests ran in the existing virtual environment with HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1 and PYTHONHASHSEED=0. In-process guards block socket connect, connect_ex, create_connection and getaddrinfo. Provider responses and direct SDK HTTP calls are mocked. No live documentation/provider requests or paid inference calls occurred.

| Check | Result |
| --- | --- |
| Focused cache/transport/pagination/date/observability/source/downstream compatibility suite | **238 passed in 12.54 s**; recorded network attempts: **0**. |
| Full offline regression suite | **859 passed in 77.63 s**; recorded network attempts: **0**. |
| Real Biopython retry loop with mocked urlopen | HTTP 429, HTTP 500 and URLError each exhaust at three mocked calls; one coordinator invocation, with sanitized diagnostics. |
| Existing 3.2C pagination cases | Passed, including later-page recovery, stable ordering, caps, missing totals and partial-cache protection. |
| Scope/hash verification | Nine existing implementation/test files changed; **126 other pre-existing source/test/data/audit files match** their starting hashes. Added the policy module, new tests and this report. |
| Static verification | All changed Python files compile; scoped diff and whitespace checks pass. |

The focused suite includes test_cache_transport, test_pubmed_pagination, test_pubmed_date_bounds, test_acquisition_observability, test_source_health_and_dates, test_retrieval_cache, test_fetch_chemrxiv, test_fetchers_and_rendering, test_filter_fallback, test_deduplication, test_pipeline_smoke, test_run_pipeline_helpers and test_precision_gates (all under tests/).

New coverage includes compatible nonempty/empty hits; changed query/provider/cap/lookback/window/date/acquisition version; canonical signatures; active vocabulary/route/profile changes; legacy and no-policy misses; expired refresh and compatible/incompatible stale fallback; stale empty/ineligible failure; partial results not cached; safe storage; Requests/urllib 429/403/500/503; invalid status values; permanent/transient/SDK-owned retries; nontransport recovery; capped waits and invalid budgets; production SDK ownership; and future timestamp rejection.

## Remaining limitations and recommendation

1. Exact-window matching is intentionally conservative and reduces normal rolling-now cache reuse. TTL/stale behavior is retained only for compatible windows. A broader snapshot/containment cache policy needs separate design and review.
2. Signed freshness is still snapshot freshness. New indexing or updates within an identical requested interval can appear after cache creation; the cache does not claim an immutable provider result set.
3. Cached lists still omit original provider totals, acquisition diagnostics and rejected candidate payloads. A cache hit cannot reconstruct those facts. The existing cached health label/timestamp remains the provenance indicator.
4. Profiles depend on explicit version maintenance for semantic implementation changes and on rebuilding sources after configuration changes. No automatic source-code hashing or signature trust/security mechanism was introduced; signatures prevent accidental configuration reuse, not malicious cache tampering.
5. Retry classification is based on sanitized status/type plus explicit SDK ownership. Mixed ChemRxiv failures can repeat the existing route chain within the bounded budget; routes are not selectively bypassed. SDK configuration overrides and unbounded transport read duration remain outside the new outer-backoff bounds.
6. Existing cache JSON writing, provider paging/recall limits and scientific date-policy limitations are unchanged. No live availability, latency or literature-recall improvement is established by these offline tests.

Recommendation: accept this phase against the requested offline criteria after reviewing the exact-window cache trade-off. Cache configuration compatibility and retry budgets are explicit, and all focused/full regressions pass. No live requests, paid API calls, commits or pushes were made. Implementation stops here for review.

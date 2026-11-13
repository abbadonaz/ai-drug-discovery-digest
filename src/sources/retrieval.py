from collections import Counter, deque
from dataclasses import dataclass, replace
from typing import Callable

from pydantic import ValidationError

from digest_core.cache import JsonSourceCache, retry_call, validate_retry_budget
from digest_core.logging import NullRunLogger
from digest_core.models import PaperRecord
from sources.dates import PublicationWindow
from sources.outcomes import SourceResult, eligible_result, error_diagnostic
from sources.acquisition import MAX_ROUTE_OBSERVATIONS
from sources.cache_policy import RetrievalCachePolicy


PaperFetcher = Callable[..., list[dict]]


@dataclass(frozen=True)
class PaperSource:
    name: str
    fetch: PaperFetcher
    cache_key: str | None = None
    accepts_window: bool = False
    cache_policy: RetrievalCachePolicy | None = None
    sdk_retry_error_types: frozenset[str] = frozenset()


class _SourceFailed(Exception):
    def __init__(self, retryable=True):
        self.retryable = retryable


def _retryable(errors, sdk_retry_error_types):
    if not errors:
        return True
    for error in errors:
        status = error.get("http_status")
        if isinstance(status, int) and 400 <= status < 500 and status not in {408, 429}:
            continue
        # Only suppress failures actually handled by this provider's SDK. Read
        # timeouts after Entrez._open, for example, have not received its retries.
        if status == 408 or error.get("error_type") not in sdk_retry_error_types:
            return True
    return False


class LiteratureRetriever:
    def __init__(self, sources: list[PaperSource], cache: JsonSourceCache | None = None,
                 cache_ttl_hours: int = 24, retry_attempts: int = 2, logger=None,
                 *, days_back=7, reference_time=None):
        self.sources = sources
        validate_retry_budget(retry_attempts)
        self.cache = cache
        self.cache_ttl_hours = cache_ttl_hours
        self.retry_attempts = retry_attempts
        self.logger = logger or NullRunLogger()
        self.days_back = days_back
        self.reference_time = reference_time
        self.last_report = None

    def fetch_all(self) -> list[dict]:
        window = PublicationWindow.recent(self.days_back, self.reference_time)
        results = [self._fetch_source(source, window) for source in self.sources]
        papers = [paper for result in results for paper in result]
        failed = sum(result.outcome == "failed" for result in results)
        degraded = any(result.errors or result.outcome in {"partial", "failed"} or not result.completed for result in results)
        status = ("failed" if results and failed == len(results) else
                  "partial" if degraded else "success" if papers else "empty")
        self.last_report = {
            "outcome": status, "paper_count": len(papers),
            "window_start": window.start.isoformat(), "window_end": window.end.isoformat(),
            "date_rejected_count": sum(sum(result.date_rejections.values()) for result in results),
            "sources": [result.diagnostics() for result in results],
        }
        self.logger.info("retrieval", "completed", **self.last_report)
        return papers

    def _validate_source_records(self, source_name, raw_papers):
        validated, rejected = [], 0
        for raw in raw_papers:
            try:
                paper = PaperRecord.model_validate({**raw, "source": raw.get("source") or source_name})
                validated.append(paper.to_dict())
            except (ValidationError, TypeError, AttributeError):
                rejected += 1
        return validated, rejected

    def _fetch_source(self, source, window):
        key = source.cache_key or source.name.lower()
        signature = source.cache_policy.signature(window, self.days_back, source.name) if source.cache_policy else None
        timer = self.logger.timer(f"source.{key}")
        errors = []
        failed_date_rejections = Counter()
        failed_acquisition = deque(maxlen=MAX_ROUTE_OBSERVATIONS)
        failed_acquisition_count = 0
        attempt = 0

        def prepare(raw, *, cache_usage="none", created_at=None):
            validated, rejected = self._validate_source_records(source.name, raw)
            result = eligible_result(validated, window, source=source.name,
                                     errors=errors + getattr(raw, "errors", []),
                                     completed=getattr(raw, "completed", True),
                                     acquisition=[*failed_acquisition, *getattr(raw, "acquisition", [])])
            result.acquisition_omitted += max(0, failed_acquisition_count - len(failed_acquisition)) + getattr(raw, "acquisition_omitted", 0)
            result.successful_route = getattr(raw, "successful_route", None)
            result.date_rejections = dict(Counter(result.date_rejections) + Counter(getattr(raw, "date_rejections", {})) + failed_date_rejections)
            result.validation_rejected = rejected
            if rejected:
                result.errors.append({"stage": "source.validation", "error_type": "InvalidRecord"})
                if not validated:
                    result.completed = False
            result.cache_usage = cache_usage
            result.cache_created_at = created_at
            return result

        def fetch():
            nonlocal attempt, failed_acquisition_count
            attempt += 1
            try:
                raw = source.fetch(window) if source.accepts_window else source.fetch()
                if not isinstance(raw, list):
                    raise TypeError("Source must return a list-compatible result")
                if isinstance(raw, SourceResult):
                    raw.acquisition = [replace(observation, attempt=attempt) for observation in raw.acquisition]
                if isinstance(raw, SourceResult) and raw.outcome == "failed":
                    errors.extend(raw.errors or [{"stage": "source.fetch", "error_type": "IncompleteResponse"}])
                    failed_date_rejections.update(raw.date_rejections)
                    failed_acquisition.extend(raw.acquisition)
                    failed_acquisition_count += len(raw.acquisition) + raw.acquisition_omitted
                    raise _SourceFailed(_retryable(raw.errors, source.sdk_retry_error_types))
                return raw
            except _SourceFailed:
                raise
            except Exception as error:
                diagnostic = error_diagnostic("source.fetch", error)
                errors.append(diagnostic)
                raise _SourceFailed(_retryable([diagnostic], source.sdk_retry_error_types)) from error

        cached = self.cache.get(key, ttl_hours=self.cache_ttl_hours, compatibility_signature=signature) if self.cache and signature else None
        if cached is not None:
            result = prepare(cached.value, cache_usage="fresh", created_at=cached.created_at.isoformat())
        else:
            try:
                raw = retry_call(fetch, attempts=self.retry_attempts, should_retry=lambda error: error.retryable)
            except Exception:
                stale = self.cache.get_stale(key, compatibility_signature=signature) if self.cache and signature else None
                result = prepare(stale.value, cache_usage="stale", created_at=stale.created_at.isoformat()) if stale else SourceResult(
                    source=source.name, completed=False, errors=errors, date_rejections=failed_date_rejections,
                    acquisition=list(failed_acquisition),
                    acquisition_omitted=max(0, failed_acquisition_count - len(failed_acquisition)))
                # Stale empty/ineligible records cannot establish fresh emptiness.
                result.completed = False
            else:
                result = prepare(raw)
                if self.cache and signature and result.completed and not result.errors:
                    self.cache.set(key, list(result), compatibility_signature=signature)
        timer.finish(**result.diagnostics())
        return result

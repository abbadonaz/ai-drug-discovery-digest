"""Bounded shallow Crossref /works acquisition; no topic or date eligibility."""
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json

from sources.acquisition import ProviderItems, diagnostic_count
from sources.chemrxiv_metadata import ChemRxivObservation, record_metadata
from sources.outcomes import error_diagnostic


CROSSREF_CAP = 200
CROSSREF_PAGE_SIZE = 50
CROSSREF_MAX_PAGES = 4
CROSSREF_ACQUISITION_VERSION = "crossref-offset-published-v1"
CROSSREF_SORT = "published"
CROSSREF_ORDER = "desc"
STOP_REASONS = ("provider_exhausted", "cap_reached", "unknown_total_short_page",
                "request_failed", "empty_page", "repeated_page", "short_page",
                "total_changed", "page_limit", "oversized_page", "parse_failed")
ISSUE_REASONS = ("duplicate_items", "empty_page", "repeated_page", "short_page",
                 "total_changed", "page_limit", "oversized_page", "parse_failed")


class CrossrefItems(ProviderItems):
    def __init__(self, cap: int):
        super().__init__(requested_records=0)
        self.cap = cap
        self.pages: list[list[dict]] = []
        self.pages_requested = 0
        self.fetched_records = 0
        self.duplicate_items = 0
        self.discarded_items = 0
        self.completed = True
        self.errors: list[dict] = []
        self.issues: dict[str, int] = {}
        self.stop_reason = "page_limit"

    def issue(self, reason: str) -> None:
        self.completed = False
        self.issues[reason] = self.issues.get(reason, 0) + 1
        # Fixed diagnostics only, never response text, URL, DOI or exception text.
        if not self.errors:
            self.errors.append(error_diagnostic("chemrxiv.crossref.pagination", ValueError()))


def _identity(item: dict) -> tuple | None:
    metadata = record_metadata(item, "chemrxiv.crossref", False)
    identifier = metadata.get("doi")
    kind = "doi"
    if identifier:
        identifier = identifier.casefold()
    else:
        kind = "provider_id"
        identifier = metadata.get("preprint_id") or metadata.get("source_identifier")
    if not identifier:
        return None
    # Explicitly different versions are never collapsed, even under one DOI.
    return kind, identifier, metadata.get("version"), metadata.get("version_id")


def collect_pages(fetch_page: Callable[[int, int], ProviderItems], cap: int = CROSSREF_CAP) -> CrossrefItems:
    if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= CROSSREF_CAP:
        raise ValueError("Crossref acquisition cap must be between 1 and 200")
    result = CrossrefItems(cap)
    seen, fingerprints = set(), set()
    unknown_total = False
    reported_total = None
    offset = 0
    for _ in range(CROSSREF_MAX_PAGES):
        rows = min(CROSSREF_PAGE_SIZE, cap - offset)
        if result.provider_total is not None:
            rows = min(rows, result.provider_total - offset)
        result.pages_requested += 1
        result.requested_records += rows
        try:
            page = fetch_page(offset, rows)
            if not isinstance(page, list):
                raise ValueError("Invalid Crossref items")
            result.fetched_records += len(page)
            if any(not isinstance(item, dict) for item in page):
                result.discarded_items += len(page)
                result.stop_reason = "parse_failed"
                result.issue("parse_failed")
                break
            total = diagnostic_count(getattr(page, "provider_total", None))
            changed = reported_total is not None and total is not None and reported_total != total
            if total is not None:
                reported_total = total
            unknown_total = unknown_total or total is None
            if result.pages_requested == 1:
                result.provider_total = total
            if changed:
                result.provider_total = None
                result.issue("total_changed")
            if unknown_total:
                result.provider_total = None
            oversized = len(page) > rows
            result.discarded_items += max(0, len(page) - rows)
            # Do not process beyond the requested budget, even for a bad provider.
            page = page[:rows]
            fingerprint = hashlib.sha256(json.dumps(page, sort_keys=True, ensure_ascii=True).encode()).digest()
            repeated = bool(page) and fingerprint in fingerprints
            fingerprints.add(fingerprint)
            unique = []
            for item in page:
                key = _identity(item)
                if repeated or key is not None and key in seen:
                    result.duplicate_items += 1
                    continue
                if key is not None:
                    seen.add(key)
                unique.append(item)
            # Providers can repeat the same identifiers with changed metadata or
            # order; byte-identical payloads are not the only repeated pages.
            repeated = repeated or bool(page) and not unique
            result.extend(unique)
            result.pages.append(unique)
            if result.duplicate_items and "duplicate_items" not in result.issues:
                result.issue("duplicate_items")
            if oversized or repeated or changed:
                result.stop_reason = "oversized_page" if oversized else "repeated_page" if repeated else "total_changed"
                if not changed:
                    result.issue(result.stop_reason)
                break
            offset += len(page)
            total = result.provider_total
            if total is not None and offset >= total:
                if offset > total:
                    result.issue("total_changed")
                    result.provider_total = None
                    result.stop_reason = "total_changed"
                else:
                    result.stop_reason = "provider_exhausted"
                break
            if not page or len(page) < rows:
                if total is not None:
                    result.stop_reason = "empty_page" if not page else "short_page"
                    result.issue(result.stop_reason)
                else:
                    result.stop_reason = "unknown_total_short_page"
                break
            if offset >= cap:
                result.stop_reason = "cap_reached"
                break
        except Exception as error:
            result.completed = False
            result.stop_reason = "request_failed"
            result.errors.append(error_diagnostic("chemrxiv.crossref", error))
            break
    else:
        result.issue("page_limit")
    return result


@dataclass
class CrossrefObservation(ChemRxivObservation):
    """Crossref-only pagination facts; shared provider/health models stay intact."""
    pagination_stop_reason: str | None = None
    pagination_issues: dict[str, int] = field(default_factory=dict)
    duplicate_items: int = 0
    unique_items: int = 0
    discarded_items: int = 0
    normalized_discarded_items: int = 0

    def observe(self, items: CrossrefItems) -> None:
        self.provider_total = items.provider_total
        self.requested_records = items.requested_records
        self.record_limit = items.cap
        self.page_limit = CROSSREF_MAX_PAGES
        self.pages_requested = self.requests_attempted = items.pages_requested
        self.search_returned_records = self.fetched_records = items.fetched_records
        self.pagination_stop_reason = items.stop_reason
        self.pagination_issues = dict(items.issues)
        self.duplicate_items = items.duplicate_items
        self.unique_items = len(items)
        self.discarded_items = items.discarded_items

    def to_dict(self) -> dict:
        result = super().to_dict()
        if self.pagination_stop_reason is None:
            return result
        accounted = self.parsed_records + sum(self.metadata_skips.values()) + sum(self.gate_skips.values())
        cap_reached = self.pagination_stop_reason == "cap_reached" or (
            (self.requested_records or 0) >= (self.record_limit or CROSSREF_CAP)
            and (self.fetched_records or 0) >= (self.record_limit or CROSSREF_CAP))
        result["pagination"] = {
            "method": "offset", "page_size": CROSSREF_PAGE_SIZE,
            "sort": CROSSREF_SORT, "order": CROSSREF_ORDER,
            "stop_reason": self.pagination_stop_reason if self.pagination_stop_reason in STOP_REASONS else "unknown",
            "issues": {key: count for key in ISSUE_REASONS
                       if (count := diagnostic_count(self.pagination_issues.get(key))) is not None and count > 0},
            "duplicate_items": diagnostic_count(self.duplicate_items),
            "unique_items": diagnostic_count(self.unique_items),
            "discarded_items": diagnostic_count(self.discarded_items),
            "normalized_discarded_items": diagnostic_count(self.normalized_discarded_items),
            "unprocessed_items": diagnostic_count(max(0, self.unique_items - accounted)),
            "cap_reached": cap_reached,
            "truncated_by_cap": (self.provider_total > (self.fetched_records or 0)
                                 if cap_reached and self.provider_total is not None else
                                 None if cap_reached else False),
            "incomplete_due_to_failure": not self.completed,
        }
        return result

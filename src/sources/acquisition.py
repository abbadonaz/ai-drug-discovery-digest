"""Bounded acquisition observations; never used to decide record eligibility."""
from dataclasses import dataclass, field
from typing import Literal


MAX_COUNT = 2**63 - 1
MAX_ROUTE_OBSERVATIONS = 12
Route = Literal["pubmed", "chemrxiv.rss", "chemrxiv.crossref", "chemrxiv.cambridge"]
ROUTES = {"pubmed", "chemrxiv.rss", "chemrxiv.crossref", "chemrxiv.cambridge"}
METADATA_REASONS = ("missing_title", "missing_abstract", "missing_url", "missing_pmid")
GATE_REASONS = ("topic_mismatch", "provider_identity_mismatch")
DATE_REASONS = ("missing", "malformed", "ambiguous_timezone", "before_window", "after_window")
MESSAGE_FIELDS = {
    "WarningList": {
        "PhraseIgnored": "warning.phrase_ignored",
        "QuotedPhraseNotFound": "warning.quoted_phrase_not_found",
        "OutputMessage": "warning.output_message",
    },
    "ErrorList": {
        "PhraseNotFound": "error.phrase_not_found",
        "FieldNotFound": "error.field_not_found",
    },
}
MESSAGE_REASONS = tuple(code for fields in MESSAGE_FIELDS.values() for code in fields.values()) + (
    "warning.other_categories", "error.other_categories", "error.reported",
)


def diagnostic_count(value: object) -> int | None:
    """Accept only bounded nonnegative integers, including provider decimal strings."""
    if isinstance(value, str):
        if not (0 < len(value) <= 19 and value.isascii() and value.isdecimal()):
            return None
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT:
        return int(value)
    return None


def _counts(values: dict, allowed: tuple[str, ...]) -> dict[str, int]:
    return {key: count for key in allowed
            if (count := diagnostic_count(values.get(key))) is not None and count > 0}


def search_messages(record: dict) -> dict[str, int]:
    """Retain fixed category names and occurrence counts, never provider message text."""
    counts = {}
    for group, fields in MESSAGE_FIELDS.items():
        values = record.get(group)
        if isinstance(values, dict):
            for name, code in fields.items():
                value = values.get(name)
                count = len(value) if isinstance(value, (list, tuple)) else int(bool(value))
                if count:
                    counts[code] = min(count, MAX_COUNT)
            unknown = len(values) - sum(name in values for name in fields)
            if unknown:
                counts[f"{group.lower().removesuffix('list')}.other_categories"] = min(unknown, MAX_COUNT)
        elif values:
            counts[f"{group.lower().removesuffix('list')}.other_categories"] = 1
    if record.get("ERROR"):
        counts["error.reported"] = 1
    return counts


class ProviderItems(list):
    """A list-compatible page carrying totals without changing its item payloads."""
    def __init__(self, items=(), *, provider_total=None, requested_records=None):
        super().__init__(items)
        self.provider_total = diagnostic_count(provider_total)
        self.requested_records = diagnostic_count(requested_records)


@dataclass
class AcquisitionObservation:
    route: Route
    attempt: int = 1
    provider_total: int | None = None
    search_returned_records: int | None = None
    requested_records: int | None = None
    fetched_records: int | None = None
    parsed_records: int = 0
    accepted_records: int = 0
    metadata_skips: dict[str, int] = field(default_factory=dict)
    gate_skips: dict[str, int] = field(default_factory=dict)
    date_rejections: dict[str, int] = field(default_factory=dict)
    provider_messages: dict[str, int] = field(default_factory=dict)
    record_limit: int | None = None
    page_limit: int = 1
    pages_requested: int = 0
    requests_attempted: int = 0
    completed: bool = False

    def finish(self, result: list) -> None:
        self.accepted_records = len(result)
        self.date_rejections = dict(getattr(result, "date_rejections", {}))
        self.completed = getattr(result, "completed", True)

    def to_dict(self) -> dict:
        total = diagnostic_count(self.provider_total)
        returned = diagnostic_count(self.search_returned_records)
        limit = diagnostic_count(self.record_limit)
        fetched = diagnostic_count(self.fetched_records)
        messages = _counts(self.provider_messages, MESSAGE_REASONS)
        coverage, reasons = "unknown", []
        if total is None:
            reasons.append("provider_total_unavailable")
        if limit is not None and returned is not None and returned >= limit:
            reasons.append("record_limit_reached")
        if not self.completed:
            coverage = "incomplete"
            reasons.append("acquisition_not_completed")
        elif total is not None and returned is not None:
            coverage = "incomplete" if total > returned else "complete"
            if total > returned:
                reasons.append("provider_total_exceeds_returned")
            elif total < returned:
                coverage = "unknown"
                reasons.append("inconsistent_provider_total")
        if messages:
            reasons.append("provider_search_messages")
            if coverage == "complete":
                coverage = "unknown"
        search_hits = ("nonzero" if (returned or 0) > 0 or (total or 0) > 0
                       else "zero" if total == 0 else "unknown")
        empty_reason = None
        if not self.accepted_records:
            empty_reason = ("acquisition_incomplete" if not self.completed else
                            "zero_search_hits" if search_hits == "zero" else
                            "zero_eligible_records" if (fetched or 0) > 0 else
                            "zero_records_returned")
        return {
            "route": self.route if self.route in ROUTES else "unknown",
            "attempt": diagnostic_count(self.attempt),
            "provider_total": total,
            "search_returned_records": returned,
            "requested_records": diagnostic_count(self.requested_records),
            "fetched_records": fetched,
            "parsed_records": diagnostic_count(self.parsed_records),
            "accepted_records": diagnostic_count(self.accepted_records),
            "metadata_skips": _counts(self.metadata_skips, METADATA_REASONS),
            "gate_skips": _counts(self.gate_skips, GATE_REASONS),
            "date_rejections": _counts(self.date_rejections, DATE_REASONS),
            "provider_messages": messages,
            "record_limit": limit,
            "page_limit": diagnostic_count(self.page_limit),
            "pages_requested": diagnostic_count(self.pages_requested),
            "requests_attempted": diagnostic_count(self.requests_attempted),
            "completed": self.completed,
            "coverage_status": coverage,
            "coverage_reasons": reasons,
            "search_hits": search_hits,
            "empty_reason": empty_reason,
        }

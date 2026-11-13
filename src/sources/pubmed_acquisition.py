"""PubMed pagination facts, extending the existing acquisition contract only for PubMed."""
from dataclasses import dataclass, replace

from sources.acquisition import AcquisitionObservation, diagnostic_count


@dataclass
class PubMedAcquisition(AcquisitionObservation):
    ids_discovered: int = 0
    unique_records_fetched: int = 0
    duplicate_ids: int = 0
    invalid_ids: int = 0
    duplicate_records: int = 0
    unrequested_records: int = 0
    parse_errors: int = 0
    fetch_batches_requested: int = 0
    search_positions_requested: int = 0
    batch_size: int = 50
    effective_record_limit: int = 0
    request_limit: int = 0
    errors_omitted: int = 0
    totals_unavailable: bool = False
    termination_reason: str = "request_failure"

    def to_dict(self) -> dict:
        # Compare totals to unique discovered IDs, not repeated search observations.
        result = AcquisitionObservation.to_dict(replace(self, search_returned_records=self.ids_discovered))
        result["search_returned_records"] = diagnostic_count(self.search_returned_records)
        if self.totals_unavailable and self.completed:
            result["coverage_status"] = "unknown"
            if "provider_total_unavailable" not in result["coverage_reasons"]:
                result["coverage_reasons"].append("provider_total_unavailable")
        result["coverage_detail"] = (
            "incomplete" if not self.completed else
            "unknown" if result["coverage_status"] == "unknown" else
            "truncated" if self.termination_reason in {"configured_cap", "provider_limit"}
            and result["coverage_status"] == "incomplete" else
            result["coverage_status"]
        )
        for name in ("ids_discovered", "unique_records_fetched", "duplicate_ids", "invalid_ids",
                     "duplicate_records", "unrequested_records", "parse_errors", "fetch_batches_requested",
                     "search_positions_requested", "batch_size", "effective_record_limit", "request_limit", "errors_omitted"):
            result[name] = diagnostic_count(getattr(self, name))
        reasons = {"request_failure", "search_failure", "fetch_failure", "response_incomplete", "total_unavailable",
                   "provider_exhausted", "provider_limit", "configured_cap", "empty_page", "repeated_page", "short_page", "missing_ids"}
        result["termination_reason"] = self.termination_reason if self.termination_reason in reasons else "unknown"
        return result

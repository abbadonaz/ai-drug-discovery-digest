"""Deterministic retrieval compatibility; policy metadata never enters paper records."""
from dataclasses import dataclass, field
import hashlib
import json

from sources.dates import PublicationWindow


DATE_POLICY_VERSION = "strict-publication-utc-v1"
WINDOW_POLICY_VERSION = "inclusive-exact-utc-window-v1"


@dataclass(frozen=True)
class RetrievalCachePolicy:
    provider: str
    scientific_query: str
    record_cap: int | None = None
    acquisition: dict[str, object] = field(default_factory=dict)
    date_policy_version: str = field(default_factory=lambda: DATE_POLICY_VERSION)
    window_policy_version: str = field(default_factory=lambda: WINDOW_POLICY_VERSION)

    def signature(self, window: PublicationWindow, days_back: int, source_name: str) -> str:
        payload = {
            "schema": 1, "provider": self.provider, "source_name": source_name,
            "query": self.scientific_query, "record_cap": self.record_cap,
            "date_policy": self.date_policy_version, "window_policy": self.window_policy_version,
            "days_back": days_back, "window_start": window.start.isoformat(), "window_end": window.end.isoformat(),
            "acquisition": self.acquisition,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def production_cache_policies(settings) -> dict[str, RetrievalCachePolicy]:
    """Fingerprint active provider vocabulary/configuration without changing it."""
    from sources import arxiv, chemrxiv, pubmed
    from sources.chemrxiv_metadata import METADATA_VERSION
    from sources.crossref_pagination import (
        CROSSREF_CAP, CROSSREF_PAGE_SIZE, CROSSREF_MAX_PAGES, CROSSREF_ACQUISITION_VERSION,
        CROSSREF_SORT, CROSSREF_ORDER,
    )
    from triage import taxonomy

    chemistry_terms = {name: getattr(taxonomy, name) for name in (
        "FETCH_KEYWORDS", "METHOD_KEYWORDS", "MOLECULAR_CONTEXT_TERMS", "COARSE_CHEMISTRY_TERMS")}
    chemistry_terms["SPARSE_CROSSREF_TERMS"] = chemrxiv.SPARSE_CROSSREF_TERMS
    return {
        "arxiv": RetrievalCachePolicy("arxiv", arxiv.QUERY, settings.arxiv_max_results,
            {"version": "arxiv-submitted-v1", "page_size": 25, "sort": "submittedDate", "date": "published"}),
        "pubmed": RetrievalCachePolicy("ncbi-pubmed", pubmed.QUERY, settings.pubmed_max_results,
            {"version": "pubmed-offset-pagination-v1", "batch_size": pubmed.PUBMED_BATCH_SIZE,
             "provider_limit": pubmed.PUBMED_SEARCH_LIMIT, "sort": "pub date", "datetype": "pdat",
             "bounds": "inclusive-utc-calendar", "date": "journal-PubDate-complete-ymd-v1"}),
        "chemrxiv": RetrievalCachePolicy("chemrxiv", json.dumps(chemistry_terms, sort_keys=True), None,
            {"version": "chemrxiv-first-nonempty-v1", "routes": [chemrxiv.CHEMRXIV_RSS,
             chemrxiv.CROSSREF_API_URL, chemrxiv.CAMBRIDGE_COE_RSS], "crossref_rows": CROSSREF_CAP,
             "crossref_acquisition": CROSSREF_ACQUISITION_VERSION,
             "crossref_page_size": CROSSREF_PAGE_SIZE, "crossref_max_pages": CROSSREF_MAX_PAGES,
             "crossref_sort": CROSSREF_SORT, "crossref_order": CROSSREF_ORDER,
             "crossref_prefix": "10.26434", "date": "published-only-complete-v1",
             "metadata_version": METADATA_VERSION}),
    }

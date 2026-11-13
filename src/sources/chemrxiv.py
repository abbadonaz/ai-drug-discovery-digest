from datetime import datetime
import html
import logging
import re

import feedparser
import requests
from triage.taxonomy import COARSE_CHEMISTRY_TERMS, keyword_match
from sources.dates import PublicationWindow, parse_publication_date
from sources.outcomes import SourceResult, eligible_result, error_diagnostic
from sources.acquisition import AcquisitionObservation, ProviderItems
from collections import Counter
from sources.chemrxiv_metadata import ChemRxivObservation, plain_text, record_metadata
from sources.crossref_pagination import (
    CROSSREF_CAP, CROSSREF_MAX_PAGES, CROSSREF_SORT, CROSSREF_ORDER,
    CrossrefItems, CrossrefObservation, collect_pages,
)


CHEMRXIV_RSS = "https://chemrxiv.org/engage/chemrxiv/rss"
CAMBRIDGE_COE_RSS = "https://www.cambridge.org/engage/rss/coe"
CROSSREF_API_URL = "https://api.crossref.org/works"

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/123.0 Safari/537.36"
    )
}

SPARSE_CROSSREF_TERMS = (
    "docking",
    "virtual screening",
    "binding affinity",
    "protein-ligand",
    "ligand design",
    "lead optimization",
    "admet",
    "qsar",
    "cheminformatics",
    "drug discovery",
    "molecular design",
    "molecular generation",
    "molecular dynamics",
    "free energy",
)
logger = logging.getLogger(__name__)

def _strip_html(text):
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _make_session():
    session = requests.Session()
    session.trust_env = False
    session.headers.update(REQUEST_HEADERS)
    return session


def _fetch_feed_xml(url):
    session = _make_session()
    response = session.get(url, timeout=30)
    response.raise_for_status()
    return response.text


def _fetch_crossref_items(days_back, rows=CROSSREF_CAP, *, reference_time=None):
    # Historical rows argument remains callable; it now bounds the whole batch.
    if isinstance(rows, bool) or not isinstance(rows, int) or not 1 <= rows <= CROSSREF_CAP:
        raise ValueError("Crossref acquisition cap must be between 1 and 200")
    session = _make_session()
    window = PublicationWindow.recent(days_back, reference_time)
    return collect_pages(lambda offset, size: _fetch_crossref_page(session, window, offset, size), rows)


def _fetch_crossref_page(session, window: PublicationWindow, offset: int, rows: int) -> ProviderItems:
    # Crossref REST /works: documented shallow offset/rows pagination, publication
    # sort and order. No tie-break/snapshot guarantee is assumed. See audit report.
    today = window.end.date().isoformat()
    from_date = window.start.date().isoformat()
    params = {
        "filter": f"from-pub-date:{from_date},until-pub-date:{today},prefix:10.26434",
        "rows": rows,
        "offset": offset,
        "sort": CROSSREF_SORT,
        "order": CROSSREF_ORDER,
    }
    headers = {
        "User-Agent": "ai-drug-discovery-digest/1.0 (mailto:chemrxiv-fetch@example.com)"
    }
    response = session.get(CROSSREF_API_URL, params=params, timeout=30, headers=headers)
    response.raise_for_status()
    payload = response.json()
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("items"), list):
        raise ValueError("Invalid Crossref response")
    return ProviderItems(message["items"],
                         provider_total=message.get("total-results"),
                         requested_records=rows)


def _is_block_page(feed_text):
    lowered = (feed_text or "").lower()
    return "enable javascript and cookies to continue" in lowered or "just a moment" in lowered


def _entry_value(entry, key):
    if isinstance(entry, dict):
        # Bypass feedparser's compatibility alias from updated to published.
        return dict.get(entry, key)
    getter = getattr(entry, "get", None)
    return getter(key) if getter else getattr(entry, key, None)


def _extract_datetime(entry):
    # An update is never a substitute for publication.
    return parse_publication_date(_entry_value(entry, "published"))[0]


def _looks_like_chemrxiv_entry(entry):
    getter = getattr(entry, "get", None)
    link = ((getter("link") if getter else getattr(entry, "link", "")) or "").lower()
    title = (getter("title") if getter else getattr(entry, "title", "")) or ""
    summary = (getter("summary") if getter else getattr(entry, "summary", "")) or ""
    text = f"{title} {summary}".lower()

    if "chemrxiv" in link or "10.26434" in link:
        return True

    chemistry_hits = sum(term in text for term in COARSE_CHEMISTRY_TERMS)
    return chemistry_hits >= 2 and keyword_match(text)


def _matches_crossref_target_domain(title, abstract):
    title = (title or "").strip()
    abstract = _strip_html(abstract or "")
    text = f"{title} {abstract}".strip()

    if keyword_match(text):
        return True

    if not title:
        return False

    # Crossref often only gives us a title, so allow a slightly looser gate here.
    if abstract and abstract.lower() != title.lower():
        return False

    lowered_title = title.lower()
    direct_hits = sum(term in lowered_title for term in SPARSE_CROSSREF_TERMS)
    chemistry_hits = sum(term in lowered_title for term in COARSE_CHEMISTRY_TERMS)
    return direct_hits >= 1 and (chemistry_hits >= 1 or "benchmark" in lowered_title)


def _parse_feed_entries(feed_text, days_back, chemrxiv_only=False, *, reference_time=None,
                        observation: AcquisitionObservation | None = None):
    observation = observation or ChemRxivObservation("chemrxiv.cambridge" if chemrxiv_only else "chemrxiv.rss")
    feed = feedparser.parse(feed_text)
    entries = list(getattr(feed, "entries", []))
    if not getattr(feed, "version", ""):
        raise ValueError("Invalid feed")
    observation.search_returned_records = len(entries)
    observation.fetched_records = len(entries)
    errors = ([error_diagnostic("chemrxiv.feed_parse", getattr(feed, "bozo_exception", ValueError()))]
              if getattr(feed, "bozo", False) else [])
    window = PublicationWindow.recent(days_back, reference_time)
    papers = []

    for entry in entries:
        getter = getattr(entry, "get", None)
        title = _strip_html((getter("title") if getter else getattr(entry, "title", "")) or "")
        summary = _strip_html((getter("summary") if getter else getattr(entry, "summary", "")) or "")
        link = (getter("link") if getter else getattr(entry, "link", "")) or ""

        if not title or not summary or not link:
            reason = "missing_title" if not title else "missing_abstract" if not summary else "missing_url"
            observation.metadata_skips[reason] = observation.metadata_skips.get(reason, 0) + 1
            continue

        if chemrxiv_only and not _looks_like_chemrxiv_entry(entry):
            observation.gate_skips["provider_identity_mismatch"] = observation.gate_skips.get("provider_identity_mismatch", 0) + 1
            continue

        if not keyword_match(f"{title} {summary}"):
            observation.gate_skips["topic_mismatch"] = observation.gate_skips.get("topic_mismatch", 0) + 1
            continue

        metadata = record_metadata({key: _entry_value(entry, key) for key in (
            "DOI", "doi", "prism_doi", "id", "guid", "dc_identifier", "preprint_id", "version", "version_id")},
            observation.route, False)
        if isinstance(observation, ChemRxivObservation):
            observation.note(metadata)
        papers.append({
            # Preserve the legacy gate inputs above; normalize only stored text.
            "title": plain_text(_entry_value(entry, "title") or ""),
            "abstract": plain_text(_entry_value(entry, "summary") or ""),
            "url": link,
            "source": "chemrxiv",
            "published": _entry_value(entry, "published") or "",
            "updated": _entry_value(entry, "updated") or "",
            **metadata,
        })
        observation.parsed_records += 1

    result = eligible_result(papers, window, source="chemrxiv", errors=errors, completed=not errors,
                             acquisition=[observation])
    observation.finish(result)
    return result


def _date_from_parts(parts):
    if len(parts) != 3:
        return None
    try:
        year = parts[0]
        month = parts[1] if len(parts) > 1 else 1
        day = parts[2] if len(parts) > 2 else 1
        return datetime(year, month, day)
    except Exception:
        return None


def _normalize_crossref_items(items: list[dict], observation: AcquisitionObservation) -> list[dict]:
    """Keep the existing metadata and scientific gates independent of paging."""
    papers = []

    for item in items:
        title = " ".join(item.get("title") or []).strip()
        if not title:
            observation.metadata_skips["missing_title"] = observation.metadata_skips.get("missing_title", 0) + 1
            continue

        published_parts = ((item.get("published") or {}).get("date-parts") or [[]])[0]
        published = _date_from_parts(published_parts)

        abstract = _strip_html(item.get("abstract") or "")
        abstract_missing = not abstract
        if not abstract:
            abstract = title

        if not _matches_crossref_target_domain(title, abstract):
            observation.gate_skips["topic_mismatch"] = observation.gate_skips.get("topic_mismatch", 0) + 1
            continue

        resource_url = (
            ((item.get("resource") or {}).get("primary") or {}).get("URL")
            or item.get("URL")
            or ""
        )
        if not resource_url:
            observation.metadata_skips["missing_url"] = observation.metadata_skips.get("missing_url", 0) + 1
            continue

        metadata = record_metadata(item, observation.route, abstract_missing)
        if isinstance(observation, ChemRxivObservation):
            observation.note(metadata)
        papers.append({
            "title": plain_text(title),
            "abstract": plain_text(title if abstract_missing else item.get("abstract") or ""),
            "url": resource_url,
            "source": "chemrxiv",
            "published": published.date().isoformat() if published else (str(published_parts) if published_parts else ""),
            "publication_date_original": item.get("published"),
            "posted_original": item.get("posted"),
            **metadata,
        })
        observation.parsed_records += 1

    return papers


def _parse_crossref_entries(days_back, *, reference_time=None,
                            observation: AcquisitionObservation | None = None):
    observation = observation or CrossrefObservation("chemrxiv.crossref", record_limit=CROSSREF_CAP)
    observation.pages_requested = observation.requests_attempted = 1
    observation.requested_records = CROSSREF_CAP
    window = PublicationWindow.recent(days_back, reference_time)
    items = _fetch_crossref_items(days_back, reference_time=window.end)
    observation.provider_total = getattr(items, "provider_total", None)
    observation.requested_records = getattr(items, "requested_records", CROSSREF_CAP)
    observation.record_limit = CROSSREF_CAP
    observation.search_returned_records = observation.fetched_records = len(items)
    if isinstance(items, CrossrefItems):
        observation.record_limit = items.cap
        observation.page_limit = CROSSREF_MAX_PAGES
        observation.pages_requested = observation.requests_attempted = items.pages_requested
        observation.search_returned_records = observation.fetched_records = items.fetched_records
        if isinstance(observation, CrossrefObservation):
            observation.observe(items)
    pages = items.pages if isinstance(items, CrossrefItems) else [items]
    papers = []
    errors = list(getattr(items, "errors", []))
    completed = getattr(items, "completed", True)
    for page in pages:
        parsed_before = observation.parsed_records
        try:
            # Commit a fully parsed page. A bad later page cannot erase earlier
            # pages; within a page retain the established all-or-error behavior.
            papers.extend(_normalize_crossref_items(page, observation))
        except Exception as error:
            errors.append(error_diagnostic("chemrxiv.crossref", error))
            completed = False
            if isinstance(observation, CrossrefObservation):
                observation.pagination_stop_reason = "parse_failed"
                observation.pagination_issues["parse_failed"] = 1
                observation.normalized_discarded_items += observation.parsed_records - parsed_before
            break
    result = eligible_result(papers, window, source="chemrxiv", acquisition=[observation],
                             errors=errors, completed=completed)
    observation.finish(result)
    return result


def fetch_chemrxiv_papers(days_back=14, *, reference_time=None):
    window = PublicationWindow.recent(days_back, reference_time)
    errors, rejected = [], Counter()
    completed = False
    observations = []
    routes = [
        ("chemrxiv.rss", lambda observation: _parse_feed_entries(_fetch_feed_xml(CHEMRXIV_RSS), days_back, reference_time=window.end, observation=observation)),
        ("chemrxiv.crossref", lambda observation: _parse_crossref_entries(days_back, reference_time=window.end, observation=observation)),
        ("chemrxiv.cambridge", lambda observation: _parse_feed_entries(_fetch_feed_xml(CAMBRIDGE_COE_RSS), days_back, chemrxiv_only=True, reference_time=window.end, observation=observation)),
    ]
    for stage, fetch in routes:
        observation = (CrossrefObservation(stage, record_limit=CROSSREF_CAP) if stage == "chemrxiv.crossref"
                       else ChemRxivObservation(stage))
        observation.pages_requested = observation.requests_attempted = 1
        observations.append(observation)
        try:
            papers = fetch(observation)
            completed = completed or papers.completed
            errors.extend(papers.errors)
            rejected.update(papers.date_rejections)
            if papers:
                return SourceResult(papers, source="chemrxiv", errors=errors, completed=papers.completed,
                                    date_rejections=rejected, acquisition=observations, successful_route=stage)
        except Exception as error:
            errors.append(error_diagnostic(stage, error))
    return SourceResult(source="chemrxiv", errors=errors, completed=completed, date_rejections=rejected,
                        acquisition=observations)


if __name__ == "__main__":
    papers = fetch_chemrxiv_papers()
    print(f"Fetched {len(papers)} ChemRxiv papers")
    for paper in papers[:5]:
        print("-", paper["title"])

import os
import logging
from datetime import datetime, timezone
from collections import Counter
from math import ceil
from xml.etree import ElementTree

from Bio import Entrez
from triage.taxonomy import build_pubmed_query
from sources.dates import PublicationWindow
from sources.outcomes import SourceResult, eligible_result, error_diagnostic
from sources.acquisition import diagnostic_count, search_messages
from sources.pubmed_acquisition import PubMedAcquisition


Entrez.email = os.getenv("ENTREZ_EMAIL", "your_email@example.com")

QUERY = build_pubmed_query()
logger = logging.getLogger(__name__)

# Candidate positions, not eligible-paper targets. PubMed ESearch exposes at most 10,000 IDs.
PUBMED_BATCH_SIZE = 50
PUBMED_SEARCH_LIMIT = 10_000


def _extract_abstract(article):
    parts = []
    for node in article.findall(".//Abstract/AbstractText"):
        label = node.attrib.get("Label")
        text = "".join(node.itertext()).strip()
        if not text:
            continue
        parts.append(f"{label}: {text}" if label else text)
    return " ".join(parts).strip()


def _extract_publication_date(article):
    year = article.findtext(".//PubDate/Year")
    month = article.findtext(".//PubDate/Month", "")
    day = article.findtext(".//PubDate/Day", "")

    month_lookup = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    }

    try:
        month_value = int(month)
    except ValueError:
        month_value = month_lookup.get(month.lower(), 0)

    try:
        return datetime(int(year), int(month_value), int(day), tzinfo=timezone.utc)
    except Exception:
        return None


def _parse_article(article) -> tuple[dict | None, str | None]:
    title = "".join(article.find(".//ArticleTitle").itertext()).strip() if article.find(".//ArticleTitle") is not None else ""
    abstract = _extract_abstract(article)
    if not title or not abstract:
        reason = "missing_title" if not title else "missing_abstract"
        return None, reason

    pmid = article.findtext(".//PMID")
    published = _extract_publication_date(article)
    if not pmid:
        return None, "missing_pmid"

    return {
        "title": title,
        "abstract": abstract,
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        "source": "pubmed",
        "pmcid": article.findtext(".//ArticleId[@IdType='pmc']", ""),
        "doi": article.findtext(".//ArticleId[@IdType='doi']", ""),
        "published": published.date().isoformat() if published else (
            article.findtext(".//PubDate/MedlineDate") or
            " ".join(article.findtext(f".//PubDate/{key}", "") for key in ("Year", "Month", "Day")).strip()
        ),
        "publication_date_original": {key: article.findtext(f".//PubDate/{key}") for key in ("Year", "Month", "Day", "MedlineDate")},
        "updated_original": {key: article.findtext(f".//DateRevised/{key}") for key in ("Year", "Month", "Day")},
    }, None


def _request_error(stage, error) -> dict:
    return error_diagnostic(stage, error)


def fetch_pubmed_papers(days_back=14, max_results=200, *, reference_time=None):
    """Acquire at most max_results candidate positions, in bounded ESearch/EFetch batches."""
    cap = diagnostic_count(max_results)
    if not isinstance(max_results, int) or cap is None:
        raise ValueError("max_results must be a nonnegative bounded integer")
    window = PublicationWindow.recent(days_back, reference_time)
    limit = min(cap, PUBMED_SEARCH_LIMIT)
    page_limit = max(1, ceil(limit / PUBMED_BATCH_SIZE))
    observation = PubMedAcquisition("pubmed", record_limit=cap, page_limit=page_limit,
        batch_size=PUBMED_BATCH_SIZE, effective_record_limit=limit, request_limit=2 * page_limit if limit else 1)
    candidates, seen, fetched = {}, set(), set()
    discovered_order = []
    errors, messages = [], Counter()
    offset, complete = 0, True

    def add_error(error):
        nonlocal complete
        complete = False
        if error not in errors:
            if len(errors) < 16:
                errors.append(error)
            else:
                observation.errors_omitted += 1

    def issue(stage, kind):
        add_error({"stage": stage, "error_type": kind})

    for _ in range(page_limit):
        size = min(PUBMED_BATCH_SIZE, limit - offset)
        observation.pages_requested += 1
        observation.requests_attempted += 1
        try:
            handle = Entrez.esearch(db="pubmed", term=QUERY, retmax=size, retstart=offset,
                sort="pub date", datetype="pdat",
                mindate=window.start.strftime("%Y/%m/%d"), maxdate=window.end.strftime("%Y/%m/%d"))
            record = Entrez.read(handle)
            messages.update(search_messages(record))
            observation.provider_messages = dict(messages)
            total = diagnostic_count(record.get("Count"))
            if observation.pages_requested == 1:
                observation.provider_total = total
            elif total is not None and observation.provider_total is not None and total != observation.provider_total:
                issue("pubmed.search", "ProviderTotalChanged")
            observation.totals_unavailable |= total is None
            ids = record["IdList"]
            if not isinstance(ids, (list, tuple)):
                raise ValueError("Invalid IdList")
        except Exception as error:
            add_error(_request_error("pubmed.search", error))
            observation.termination_reason = "search_failure"
            break

        observation.search_returned_records = (observation.search_returned_records or 0) + len(ids)
        observation.search_positions_requested += size
        if len(ids) > size:
            issue("pubmed.search", "OversizedSearchPage")
        new_ids = []
        for pmid in ids[:size]:
            if not isinstance(pmid, str) or not (pmid.isascii() and pmid.isdecimal() and len(pmid) <= 20):
                observation.invalid_ids += 1
                issue("pubmed.search", "InvalidPMID")
                continue
            if pmid in seen:
                observation.duplicate_ids += 1
                continue
            seen.add(pmid)
            new_ids.append(pmid)
            discovered_order.append(pmid)
        observation.ids_discovered = len(seen)
        observation.requested_records = (observation.requested_records or 0) + len(new_ids)
        if new_ids:
            observation.fetch_batches_requested += 1
            observation.requests_attempted += 1
            try:
                fetch_handle = Entrez.efetch(db="pubmed", id=",".join(new_ids), rettype="abstract", retmode="xml")
                root = ElementTree.fromstring(fetch_handle.read())
                if root.tag != "PubmedArticleSet":
                    raise ValueError("Invalid PubMed response")
                articles = root.findall(".//PubmedArticle")
                observation.fetched_records = (observation.fetched_records or 0) + len(articles)
                batch_seen = set()
                for article in articles:
                    pmid = article.findtext(".//PMID")
                    if pmid:
                        if pmid not in new_ids:
                            observation.unrequested_records += 1
                            issue("pubmed.fetch", "UnexpectedPMID")
                            continue
                        if pmid in batch_seen:
                            observation.duplicate_records += 1
                            continue
                        batch_seen.add(pmid)
                        fetched.add(pmid)
                    try:
                        paper, skip = _parse_article(article)
                    except Exception as error:
                        observation.parse_errors += 1
                        add_error(_request_error("pubmed.parse", error))
                        continue
                    if skip:
                        observation.metadata_skips[skip] = observation.metadata_skips.get(skip, 0) + 1
                    elif paper is not None:
                        candidates[pmid] = paper
                observation.unique_records_fetched = len(fetched)
                observation.parsed_records = len(candidates)
                if not set(new_ids).issubset(batch_seen):
                    issue("pubmed.fetch", "IncompleteResponse")
            except Exception as error:
                add_error(_request_error("pubmed.fetch", error))
                observation.termination_reason = "fetch_failure"
                break
        elif observation.fetched_records is None and not ids:
            observation.fetched_records = 0

        offset += size
        total = observation.provider_total
        if not complete:
            observation.termination_reason = "response_incomplete"
            break
        if observation.totals_unavailable:
            if ids and not new_ids:
                issue("pubmed.search", "RepeatedSearchPage")
                observation.termination_reason = "repeated_page"
                break
            if len(ids) < size or offset >= limit:
                observation.termination_reason = "total_unavailable"
                break
            continue
        target = min(total, limit)
        if len(seen) >= target:
            observation.termination_reason = ("provider_exhausted" if len(seen) >= total else
                "provider_limit" if limit < cap else "configured_cap")
            break
        if not ids:
            issue("pubmed.search", "UnexpectedEmptyPage")
            observation.termination_reason = "empty_page"
            break
        if not new_ids:
            issue("pubmed.search", "RepeatedSearchPage")
            observation.termination_reason = "repeated_page"
            break
        if len(ids) < size:
            issue("pubmed.search", "ShortSearchPage")
            observation.termination_reason = "short_page"
            break
        if offset >= target:
            issue("pubmed.search", "MissingSearchIDs")
            observation.termination_reason = "missing_ids"
            break
    # Return in first-discovered PMID order, even if EFetch reordered its records.
    result = eligible_result([candidates[pmid] for pmid in discovered_order if pmid in candidates], window,
        source="pubmed", errors=errors, completed=complete, acquisition=[observation])
    observation.finish(result)
    return result

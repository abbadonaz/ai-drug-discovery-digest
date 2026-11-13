"""Offline acquisition diagnostics must not influence paper eligibility or health."""
from datetime import datetime, timezone
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from digest_core.cache import JsonSourceCache
from digest_core.logging import RunLogger
from sources import chemrxiv, pubmed
from sources.acquisition import AcquisitionObservation, ProviderItems, diagnostic_count
from sources.outcomes import SourceResult
from sources.cache_policy import RetrievalCachePolicy
from sources.dates import PublicationWindow
from sources.retrieval import LiteratureRetriever, PaperSource


NOW = datetime(2026, 4, 7, 12, tzinfo=timezone.utc)
CACHE_POLICY = RetrievalCachePolicy("pubmed", "offline fixture query", 200)
CACHE_SIGNATURE = CACHE_POLICY.signature(PublicationWindow.recent(7, NOW), 7, "PubMed")
SECRET = "api_key=PRIVATE user@example.org https://user:password@example.org/"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network disabled for acquisition tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def article(pmid="1", title="Molecular docking", abstract="Drug discovery.", day=6):
    return (f"<PubmedArticle><PMID>{pmid}</PMID><ArticleTitle>{title}</ArticleTitle>"
            f"<Abstract><AbstractText>{abstract}</AbstractText></Abstract>"
            f"<PubDate><Year>2026</Year><Month>4</Month><Day>{day}</Day></PubDate></PubmedArticle>")


def pubmed_response(monkeypatch, record, articles=""):
    search = Mock(return_value=object())
    fetch = Mock(return_value=SimpleNamespace(read=lambda: f"<PubmedArticleSet>{articles}</PubmedArticleSet>"))
    monkeypatch.setattr(pubmed.Entrez, "esearch", search)
    monkeypatch.setattr(pubmed.Entrez, "read", lambda _: record)
    monkeypatch.setattr(pubmed.Entrez, "efetch", fetch)
    return search, fetch


def observation(result, index=0):
    return result.diagnostics()["acquisition"]["routes"][index]


def crossref_item(**updates):
    return {"title": ["Docking benchmark for ligand design"], "URL": "https://doi.org/10.26434/fixture",
            "published": {"date-parts": [[2026, 4, 6]]}, **updates}


def feed(entries):
    return f'<rss version="2.0"><channel>{entries}</channel></rss>'


def entry(title="Molecular docking", summary="Virtual screening for drug discovery.",
          url="https://chemrxiv.org/test", published="Mon, 06 Apr 2026 12:00:00 GMT"):
    return (f"<item><title>{title}</title><description>{summary}</description>"
            f"<link>{url}</link><pubDate>{published}</pubDate></item>")


def test_pubmed_zero_search_hits_is_distinct_from_zero_eligible(monkeypatch):
    search, fetch = pubmed_response(monkeypatch, {"Count": "0", "IdList": []})
    empty_search = pubmed.fetch_pubmed_papers(reference_time=NOW)
    a = observation(empty_search)
    assert empty_search == [] and empty_search.outcome == "empty" and empty_search.errors == []
    assert (a["provider_total"], a["requested_records"], a["fetched_records"], a["accepted_records"]) == (0, 0, 0, 0)
    assert a["search_hits"] == "zero" and a["empty_reason"] == "zero_search_hits"
    assert a["requests_attempted"] == 1 and a["coverage_status"] == "complete"
    fetch.assert_not_called()

    pubmed_response(monkeypatch, {"Count": "2", "IdList": ["1", "2"]}, article(day=9) + article("2", day=""))
    rejected = pubmed.fetch_pubmed_papers(reference_time=NOW)
    b = observation(rejected)
    assert rejected == [] and rejected.outcome == "empty" and rejected.errors == []
    assert b["search_hits"] == "nonzero" and b["empty_reason"] == "zero_eligible_records"
    assert (b["requested_records"], b["fetched_records"], b["parsed_records"]) == (2, 2, 2)
    assert b["date_rejections"] == rejected.date_rejections == {"after_window": 1, "malformed": 1}
    assert b["requests_attempted"] == 2


def test_pubmed_metadata_counters_and_exact_normalized_record(monkeypatch):
    articles = article("1", title="") + article("2", abstract="") + article(pmid="") + article("3")
    search, fetch = pubmed_response(monkeypatch, {"Count": "3", "IdList": ["1", "2", "3"]}, articles)
    result = pubmed.fetch_pubmed_papers(days_back=7, max_results=3, reference_time=NOW)
    assert result == [{
        "title": "Molecular docking", "abstract": "Drug discovery.",
        "url": "https://pubmed.ncbi.nlm.nih.gov/3/", "source": "pubmed", "pmcid": "", "doi": "",
        "published": "2026-04-06T00:00:00+00:00", "published_original": "2026-04-06",
        "publication_date_original": {"Year": "2026", "Month": "4", "Day": "6", "MedlineDate": None},
        "updated_original": {"Year": None, "Month": None, "Day": None},
    }]
    a = observation(result)
    assert a["metadata_skips"] == {"missing_title": 1, "missing_abstract": 1, "missing_pmid": 1}
    assert (a["fetched_records"], a["parsed_records"], a["accepted_records"]) == (4, 1, 1)
    assert result.outcome == "success" and result.completed and not result.errors
    search.assert_called_once_with(db="pubmed", term=pubmed.QUERY, retmax=3, retstart=0, sort="pub date",
                                   datetype="pdat", mindate="2026/03/31", maxdate="2026/04/07")
    fetch.assert_called_once_with(db="pubmed", id="1,2,3", rettype="abstract", retmode="xml")
    assert json.loads(json.dumps(result)) == list(result)  # Diagnostics never enter paper JSON.


@pytest.mark.parametrize("total", [None, "invalid", "-1", "9" * 5000, SECRET, True])
def test_pubmed_missing_or_invalid_totals_remain_unknown_and_do_not_change_records(monkeypatch, total):
    record = {"IdList": ["1"]}
    if total is not None:
        record["Count"] = total
    pubmed_response(monkeypatch, record, article())
    result = pubmed.fetch_pubmed_papers(reference_time=NOW)
    a = observation(result)
    assert len(result) == 1 and result.outcome == "success"
    assert a["provider_total"] is None and a["coverage_status"] == "unknown"
    assert a["coverage_reasons"] == ["provider_total_unavailable"]


def test_pubmed_missing_total_and_empty_ids_do_not_assert_zero_hits(monkeypatch):
    pubmed_response(monkeypatch, {"IdList": []})
    result = pubmed.fetch_pubmed_papers(reference_time=NOW)
    assert result.outcome == "empty"
    assert observation(result)["search_hits"] == "unknown"
    assert observation(result)["empty_reason"] == "zero_records_returned"


def test_pubmed_caps_and_search_messages_are_observations_only(monkeypatch):
    pubmed_response(monkeypatch, {
        "Count": "1000", "IdList": ["1"],
        "WarningList": {"PhraseIgnored": [SECRET] * 2000, "OutputMessage": SECRET, SECRET: SECRET},
        "ErrorList": {"FieldNotFound": [SECRET], "PhraseNotFound": [SECRET]}, "ERROR": SECRET,
        "QueryTranslation": SECRET,
    }, article())
    result = pubmed.fetch_pubmed_papers(max_results=1, reference_time=NOW)
    a = observation(result)
    assert len(result) == 1 and result.outcome == "success" and not result.errors
    assert a["record_limit"] == 1 and a["page_limit"] == a["pages_requested"] == 1
    assert a["coverage_status"] == "incomplete"
    assert a["coverage_reasons"] == ["record_limit_reached", "provider_total_exceeds_returned", "provider_search_messages"]
    assert a["provider_messages"] == {"warning.phrase_ignored": 2000, "warning.output_message": 1,
                                       "warning.other_categories": 1, "error.phrase_not_found": 1,
                                       "error.field_not_found": 1, "error.reported": 1}
    serialized = json.dumps(result.diagnostics())
    assert len(serialized) < 3000
    assert "PRIVATE" not in serialized and "example.org" not in serialized and "password" not in serialized


def test_pubmed_search_messages_survive_missing_id_list_without_changing_failure(monkeypatch):
    pubmed_response(monkeypatch, {"Count": "0", "ErrorList": {"PhraseNotFound": [SECRET]}})
    result = pubmed.fetch_pubmed_papers(reference_time=NOW)
    assert result.outcome == "failed"
    assert result.errors == [{"stage": "pubmed.search", "error_type": "KeyError"}]
    assert observation(result)["provider_messages"] == {"error.phrase_not_found": 1}
    assert observation(result)["coverage_status"] == "incomplete"


def test_pubmed_incomplete_fetch_preserves_old_health_and_counts(monkeypatch):
    pubmed_response(monkeypatch, {"Count": "2", "IdList": ["1", "2"]}, article())
    result = pubmed.fetch_pubmed_papers(reference_time=NOW)
    assert len(result) == 1 and result.outcome == "partial" and not result.completed
    a = observation(result)
    assert a["requested_records"] == 2 and a["fetched_records"] == 1 and a["accepted_records"] == 1
    assert a["coverage_status"] == "incomplete"


def test_feed_metadata_topic_and_date_counts_preserve_accepted_record():
    xml = feed(entry(title="") + entry(summary="") + entry(url="") + entry(title="No match", summary="No match")
               + entry(published="Mon, 01 Jan 2024 12:00:00 GMT") + entry())
    result = chemrxiv._parse_feed_entries(xml, 7, reference_time=NOW)
    assert result == [{"title": "Molecular docking", "abstract": "Virtual screening for drug discovery.",
                       "url": "https://chemrxiv.org/test", "source": "chemrxiv",
                       "published": "2026-04-06T12:00:00+00:00", "updated": "",
                       "published_original": "Mon, 06 Apr 2026 12:00:00 GMT",
                       "retrieval_route": "chemrxiv.rss", "abstract_missing": False,
                       "abstract_source": "provider", "doi_status": "missing"}]
    a = observation(result)
    assert (a["fetched_records"], a["parsed_records"], a["accepted_records"]) == (6, 2, 1)
    assert a["metadata_skips"] == {"missing_title": 1, "missing_abstract": 1, "missing_url": 1}
    assert a["gate_skips"] == {"topic_mismatch": 1} and a["date_rejections"] == {"before_window": 1}
    assert a["provider_total"] is None and a["coverage_status"] == "unknown"


def test_crossref_transport_exposes_total_with_bounded_first_page(monkeypatch):
    get = Mock(return_value=SimpleNamespace(raise_for_status=lambda: None,
        json=lambda: {"message": {"items": [crossref_item()], "total-results": 501, "ignored": SECRET}}))
    monkeypatch.setattr(chemrxiv, "_make_session", lambda: SimpleNamespace(get=get))
    items = chemrxiv._fetch_crossref_items(7, reference_time=NOW)
    assert isinstance(items, list) and items == [crossref_item()]
    assert items.provider_total == 501 and items.requested_records == 50
    assert not items.completed and items.stop_reason == "short_page"
    assert json.loads(json.dumps(items)) == [crossref_item()]
    kwargs = get.call_args.kwargs
    assert kwargs["params"] == {"filter": "from-pub-date:2026-03-31,until-pub-date:2026-04-07,prefix:10.26434", "rows": 50,
                                "offset": 0, "sort": "published", "order": "desc"}
    assert kwargs["timeout"] == 30 and get.call_count == 1


@pytest.mark.parametrize("total,coverage", [(None, "unknown"), ("500", "incomplete"), ("5", "complete")])
def test_crossref_metadata_date_and_topic_counters(monkeypatch, total, coverage):
    items = ProviderItems([crossref_item(title=[]), crossref_item(URL=""),
                           crossref_item(title=["No matching topic"]),
                           crossref_item(published={"date-parts": [[2026, 4]]}), crossref_item()],
                          provider_total=total, requested_records=200)
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: items)
    result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    a = observation(result)
    assert len(result) == 1 and result.outcome == "success"
    assert (a["requested_records"], a["fetched_records"], a["parsed_records"], a["accepted_records"]) == (200, 5, 2, 1)
    assert a["metadata_skips"] == {"missing_title": 1, "missing_url": 1}
    assert a["gate_skips"] == {"topic_mismatch": 1} and a["date_rejections"] == {"malformed": 1}
    assert a["coverage_status"] == coverage


def test_partial_crossref_fallback_names_supplier_without_visiting_cambridge(monkeypatch):
    failure = requests.HTTPError(SECRET, response=SimpleNamespace(status_code=403))
    feeds = Mock(side_effect=failure)
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", feeds)
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: ProviderItems(
        [crossref_item()], provider_total=300, requested_records=200))
    result = chemrxiv.fetch_chemrxiv_papers(reference_time=NOW)
    assert len(result) == 1 and result.completed and result.outcome == "partial"
    assert result.errors == [{"stage": "chemrxiv.rss", "error_type": "HTTPError", "http_status": 403}]
    acquisition = result.diagnostics()["acquisition"]
    assert acquisition["successful_route"] == "chemrxiv.crossref"
    assert [r["route"] for r in acquisition["routes"]] == ["chemrxiv.rss", "chemrxiv.crossref"]
    assert acquisition["routes"][0]["fetched_records"] is None
    assert acquisition["routes"][1]["accepted_records"] == 1
    feeds.assert_called_once_with(chemrxiv.CHEMRXIV_RSS)
    assert "PRIVATE" not in json.dumps(result.diagnostics())


def test_primary_success_still_stops_fallback(monkeypatch):
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", lambda _: feed(entry()))
    crossref = Mock(side_effect=AssertionError("Fallback must remain uncalled"))
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", crossref)
    result = chemrxiv.fetch_chemrxiv_papers(reference_time=NOW)
    assert result.outcome == "success" and len(result) == 1
    assert result.diagnostics()["acquisition"]["successful_route"] == "chemrxiv.rss"
    assert len(result.acquisition) == 1
    crossref.assert_not_called()


def test_crossref_parse_exception_retains_observed_counts_without_salvaging_records(monkeypatch):
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", lambda _: feed(""))
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: ProviderItems(
        [crossref_item(), crossref_item(title=[123])], provider_total=2, requested_records=200))
    result = chemrxiv.fetch_chemrxiv_papers(reference_time=NOW)
    # The existing fallback discards a route that raises, even after parsing usable metadata.
    assert result == [] and result.outcome == "partial" and result.completed
    assert result.errors == [{"stage": "chemrxiv.crossref", "error_type": "TypeError"}]
    a = observation(result, 1)
    assert (a["fetched_records"], a["parsed_records"], a["accepted_records"]) == (2, 1, 0)
    assert not a["completed"] and a["coverage_status"] == "incomplete"
    assert result.successful_route is None


def test_cambridge_supplier_and_identity_skips_after_empty_routes(monkeypatch):
    feeds = Mock(side_effect=[feed(""), feed(entry(url="https://other.example/paper", summary="A docking report.") + entry())])
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", feeds)
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: [])
    result = chemrxiv.fetch_chemrxiv_papers(reference_time=NOW)
    assert result.outcome == "success" and len(result) == 1
    assert result.successful_route == "chemrxiv.cambridge"
    assert observation(result, 2)["gate_skips"] == {"provider_identity_mismatch": 1}
    assert len(result.acquisition) == 3


def test_missing_totals_with_empty_routes_remain_unknown_not_zero_search_hits(monkeypatch):
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", lambda _: feed(""))
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: [])
    result = chemrxiv.fetch_chemrxiv_papers(reference_time=NOW)
    assert result.outcome == "empty" and result.successful_route is None
    assert all(r["search_hits"] == "unknown" and r["empty_reason"] == "zero_records_returned"
               for r in result.diagnostics()["acquisition"]["routes"])


def test_all_failed_routes_keep_existing_health_and_bounded_diagnostics(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError(SECRET * 10000)
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", fail)
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", fail)
    result = chemrxiv.fetch_chemrxiv_papers(reference_time=NOW)
    assert result.outcome == "failed" and len(result.errors) == 3
    assert result.successful_route is None and len(result.acquisition) == 3
    encoded = json.dumps(result.diagnostics())
    assert len(encoded) < 5000 and "PRIVATE" not in encoded and "password" not in encoded


def test_acquisition_reaches_logged_health_but_not_cache_payload(monkeypatch, tmp_path, capsys):
    pubmed_response(monkeypatch, {"Count": "0", "IdList": []})
    fetch = Mock(side_effect=lambda: pubmed.fetch_pubmed_papers(reference_time=NOW))
    cache = JsonSourceCache(tmp_path)
    retriever = LiteratureRetriever([PaperSource("PubMed", fetch, cache_policy=CACHE_POLICY)], reference_time=NOW,
                                   cache=cache, logger=RunLogger("offline-observability"))
    assert retriever.fetch_all() == []
    report = retriever.last_report["sources"][0]
    assert report["acquisition"]["routes"][0]["empty_reason"] == "zero_search_hits"
    assert report["outcome"] == "empty"
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any(e.get("acquisition") == report["acquisition"] for e in events)
    cached = json.loads((tmp_path / "pubmed.json").read_text(encoding="utf-8"))
    assert set(cached) == {"created_at", "value", "compatibility_signature"} and cached["value"] == []
    assert cached["compatibility_signature"] == CACHE_SIGNATURE
    retriever.fetch_all()
    report = retriever.last_report["sources"][0]
    assert report["outcome"] == "cached" and report["cache_usage"] == "fresh"
    assert "acquisition" not in report  # Cache contains no original acquisition observations.
    assert fetch.call_count == 1


def test_retry_observations_survive_stale_cache_without_claiming_live_success(monkeypatch, tmp_path):
    def fail(**kwargs):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(pubmed.Entrez, "esearch", fail)
    monkeypatch.setattr("digest_core.cache.time.sleep", lambda _: None)
    cache = JsonSourceCache(tmp_path)
    paper = {"title": "Cached", "abstract": "Drug discovery.", "url": "https://example.org/paper",
             "source": "pubmed", "published": "2026-04-06"}
    cache.set("pubmed", [paper], compatibility_signature=CACHE_SIGNATURE)
    previous = (tmp_path / "pubmed.json").read_bytes()
    retriever = LiteratureRetriever([PaperSource("PubMed", lambda: pubmed.fetch_pubmed_papers(reference_time=NOW), cache_policy=CACHE_POLICY)],
        reference_time=NOW, cache=cache, cache_ttl_hours=-1, retry_attempts=2)
    assert len(retriever.fetch_all()) == 1
    report = retriever.last_report["sources"][0]
    assert report["outcome"] == "cached" and not report["completed"]
    assert [r["attempt"] for r in report["acquisition"]["routes"]] == [1, 2]
    assert all(r["accepted_records"] == 0 and not r["completed"] for r in report["acquisition"]["routes"])
    assert report["acquisition"]["successful_route"] is None
    assert (tmp_path / "pubmed.json").read_bytes() == previous


def test_acquisition_history_is_bounded_and_latest_observations_preserved():
    result = SourceResult(completed=False, acquisition=[
        AcquisitionObservation("pubmed", attempt=i, requests_attempted=1) for i in range(1, 16)])
    a = result.diagnostics()["acquisition"]
    assert len(a["routes"]) == 12 and a["omitted_route_observations"] == 3
    assert [r["attempt"] for r in a["routes"]] == list(range(4, 16))


@pytest.mark.parametrize("value", [None, True, -1, 1.5, "1.5", "9" * 5000, SECRET])
def test_diagnostic_counts_are_bounded_without_echoing_provider_values(value):
    assert diagnostic_count(value) is None


def test_observation_serialization_drops_arbitrary_counter_keys():
    a = AcquisitionObservation("pubmed", metadata_skips={SECRET: 1, "missing_title": 2},
        provider_messages={SECRET: 1}, gate_skips={SECRET: 1}, date_rejections={SECRET: 1})
    encoded = json.dumps(a.to_dict())
    assert SECRET not in encoded and a.to_dict()["metadata_skips"] == {"missing_title": 2}

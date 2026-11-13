"""Date-bounded PubMed requests with the existing strict local eligibility policy."""
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sources import pubmed
from sources.retrieval import LiteratureRetriever, PaperSource


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network prohibited in PubMed date-bound tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def article(pmid, date_xml, other_dates=""):
    return (f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article>"
            "<ArticleTitle>Molecular docking</ArticleTitle><Abstract>"
            "<AbstractText>Drug discovery.</AbstractText></Abstract><Journal><JournalIssue>"
            f"<PubDate>{date_xml}</PubDate></JournalIssue></Journal>{other_dates}"
            "</Article></MedlineCitation></PubmedArticle>")


def date_xml(year, month, day):
    return f"<Year>{year}</Year><Month>{month}</Month><Day>{day}</Day>"


def response(monkeypatch, ids=(), articles="", total="0"):
    search = Mock(return_value=object())
    fetch = Mock(return_value=SimpleNamespace(read=lambda: f"<PubmedArticleSet>{articles}</PubmedArticleSet>"))
    monkeypatch.setattr(pubmed.Entrez, "esearch", search)
    monkeypatch.setattr(pubmed.Entrez, "read", lambda _: {"Count": total, "IdList": list(ids)})
    monkeypatch.setattr(pubmed.Entrez, "efetch", fetch)
    return search, fetch


@pytest.mark.parametrize("reference,days_back,mindate,maxdate", [
    ("2026-04-07T00:00:00Z", 7, "2026/03/31", "2026/04/07"),
    ("2026-04-07T12:34:56Z", 7, "2026/03/31", "2026/04/07"),
    ("2026-04-07T00:30:00+02:00", 7, "2026/03/30", "2026/04/06"),
    ("2026-04-07T23:30:00-02:00", 7, "2026/04/01", "2026/04/08"),
    ("2026-01-01T00:30:00+02:00", 7, "2025/12/24", "2025/12/31"),
    ("2024-03-01T00:00:00Z", 1, "2024/02/29", "2024/03/01"),
    ("2026-04-07T12:00:00Z", 0, "2026/04/07", "2026/04/07"),
])
def test_request_bounds_use_inclusive_utc_calendar_dates(monkeypatch, reference, days_back, mindate, maxdate):
    search, fetch = response(monkeypatch)
    result = pubmed.fetch_pubmed_papers(days_back, 17, reference_time=reference)
    search.assert_called_once_with(db="pubmed", term=pubmed.QUERY, retmax=17, retstart=0, sort="pub date",
                                   datetype="pdat", mindate=mindate, maxdate=maxdate)
    fetch.assert_not_called()
    assert result == [] and result.outcome == "empty" and result.completed


def test_exact_midnight_lower_and_upper_boundaries_remain_inclusive(monkeypatch):
    records = [article("1", date_xml(2026, 3, 30)), article("2", date_xml(2026, 3, 31)),
               article("3", date_xml(2026, 4, 7)), article("4", date_xml(2026, 4, 8))]
    search, fetch = response(monkeypatch, ["1", "2", "3", "4"], "".join(records), "4")
    result = pubmed.fetch_pubmed_papers(7, reference_time="2026-04-07T00:00:00Z")
    assert [p["url"] for p in result] == ["https://pubmed.ncbi.nlm.nih.gov/2/", "https://pubmed.ncbi.nlm.nih.gov/3/"]
    assert [p["published"] for p in result] == ["2026-03-31T00:00:00+00:00", "2026-04-07T00:00:00+00:00"]
    assert result.date_rejections == {"before_window": 1, "after_window": 1}
    assert result.outcome == "success" and result.completed and not result.errors
    assert search.call_args.kwargs["mindate"] == "2026/03/31"
    assert search.call_args.kwargs["maxdate"] == "2026/04/07"
    assert search.call_count == fetch.call_count == 1


def test_inclusive_server_day_does_not_relax_exact_shared_local_window(monkeypatch):
    # UTC reference is April 6 22:30, so lower calendar day is March 30;
    # that day's midnight still precedes the exact March 30 22:30 lower bound.
    search, fetch = response(monkeypatch, ["1", "2"],
        article("1", date_xml(2026, 3, 30)) + article("2", date_xml(2026, 4, 6)), "2")
    retriever = LiteratureRetriever([PaperSource("PubMed", lambda w: pubmed.fetch_pubmed_papers(
        7, reference_time=w.end), accepts_window=True)],
        reference_time="2026-04-07T00:30:00+02:00", days_back=7)
    result = retriever.fetch_all()
    assert [p["published"] for p in result] == ["2026-04-06T00:00:00+00:00"]
    assert search.call_args.kwargs["mindate"] == "2026/03/30"
    assert search.call_args.kwargs["maxdate"] == "2026/04/06"
    report = retriever.last_report
    assert report["window_start"] == "2026-03-30T22:30:00+00:00"
    assert report["window_end"] == "2026-04-06T22:30:00+00:00"
    assert report["outcome"] == "success" and report["date_rejected_count"] == 1
    a = report["sources"][0]["acquisition"]["routes"][0]
    assert (a["provider_total"], a["fetched_records"], a["parsed_records"], a["accepted_records"]) == (2, 2, 2, 1)
    assert a["date_rejections"] == {"before_window": 1}


def test_zero_day_window_uses_exact_time_after_calendar_day_search(monkeypatch):
    response(monkeypatch, ["1"], article("1", date_xml(2026, 4, 7)), "1")
    midnight = pubmed.fetch_pubmed_papers(0, reference_time="2026-04-07T00:00:00Z")
    midday = pubmed.fetch_pubmed_papers(0, reference_time="2026-04-07T12:00:00Z")
    assert len(midnight) == 1 and midnight.outcome == "success"
    assert midday == [] and midday.outcome == "empty" and midday.date_rejections == {"before_window": 1}


@pytest.mark.parametrize("date,reason", [
    (date_xml(2027, 1, 1), "after_window"),
    (date_xml(2026, 3, 1), "before_window"),
    ("", "missing"),
    ("<Year>2026</Year><Month>4</Month>", "malformed"),
    ("<MedlineDate>2026 Apr-May</MedlineDate>", "malformed"),
    (date_xml(2026, 2, 30), "malformed"),
])
def test_server_candidates_still_require_complete_in_window_journal_pubdate(monkeypatch, date, reason):
    # Mocked indexed publication match plus in-window alternative dates cannot
    # substitute for the existing journal PubDate eligibility source.
    alternatives = ("<ArticleDate DateType='Electronic'>" + date_xml(2026, 4, 6) + "</ArticleDate>"
                    "<DateRevised>" + date_xml(2026, 4, 6) + "</DateRevised>"
                    "<PubMedPubDate PubStatus='entrez'>" + date_xml(2026, 4, 6) + "</PubMedPubDate>")
    search, fetch = response(monkeypatch, ["1"], article("1", date, alternatives), "1")
    result = pubmed.fetch_pubmed_papers(7, reference_time="2026-04-07T12:00:00Z")
    assert result == [] and result.outcome == "empty" and result.completed and not result.errors
    a = result.diagnostics()["acquisition"]["routes"][0]
    assert (a["provider_total"], a["requested_records"], a["fetched_records"], a["parsed_records"], a["accepted_records"]) == (1, 1, 1, 1, 0)
    assert a["date_rejections"] == result.date_rejections == {reason: 1}
    assert a["search_hits"] == "nonzero" and a["empty_reason"] == "zero_eligible_records"
    assert search.call_args.kwargs["datetype"] == "pdat"
    assert search.call_count == fetch.call_count == 1


def test_zero_provider_hits_remains_distinct_from_date_empty(monkeypatch):
    search, fetch = response(monkeypatch)
    result = pubmed.fetch_pubmed_papers(7, reference_time="2026-04-07T12:00:00Z")
    a = result.diagnostics()["acquisition"]["routes"][0]
    assert result == [] and result.outcome == "empty" and result.date_rejections == {}
    assert a["provider_total"] == 0 and a["fetched_records"] == a["accepted_records"] == 0
    assert a["search_hits"] == "zero" and a["empty_reason"] == "zero_search_hits"
    assert a["coverage_status"] == "complete" and a["requests_attempted"] == 1
    fetch.assert_not_called()


def test_limits_single_page_and_diagnostics_are_preserved(monkeypatch):
    search, fetch = response(monkeypatch, ["1", "2"],
        article("1", date_xml(2026, 4, 6)) + article("2", date_xml(2027, 1, 1)), "1000")
    result = pubmed.fetch_pubmed_papers(7, 2, reference_time="2026-04-07T12:00:00Z")
    search.assert_called_once_with(db="pubmed", term=pubmed.QUERY, retmax=2, retstart=0, sort="pub date",
                                   datetype="pdat", mindate="2026/03/31", maxdate="2026/04/07")
    fetch.assert_called_once_with(db="pubmed", id="1,2", rettype="abstract", retmode="xml")
    assert len(result) == 1 and result.outcome == "success" and not result.errors
    a = result.diagnostics()["acquisition"]["routes"][0]
    assert (a["provider_total"], a["fetched_records"], a["accepted_records"]) == (1000, 2, 1)
    assert a["coverage_status"] == "incomplete" and a["date_rejections"] == {"after_window": 1}
    assert a["record_limit"] == 2 and a["page_limit"] == a["pages_requested"] == 1
    assert a["requests_attempted"] == 2
    assert json.loads(json.dumps(result)) == list(result)


def test_defaults_and_missing_provider_totals_remain_unchanged(monkeypatch):
    search, fetch = response(monkeypatch, ["1"], article("1", date_xml(2026, 4, 6)), total=None)
    result = pubmed.fetch_pubmed_papers(reference_time="2026-04-07T12:00:00Z")
    assert search.call_args.kwargs["retmax"] == pubmed.PUBMED_BATCH_SIZE
    assert result.diagnostics()["acquisition"]["routes"][0]["record_limit"] == 200
    assert search.call_args.kwargs["mindate"] == "2026/03/24"  # Direct adapter default is 14 days.
    assert result.outcome == "success"
    a = result.diagnostics()["acquisition"]["routes"][0]
    assert a["provider_total"] is None and a["coverage_status"] == "unknown"


def test_esearch_failure_health_remains_failed_with_sanitized_diagnostics(monkeypatch):
    search, fetch = response(monkeypatch)
    search.side_effect = RuntimeError("private@example.org api_key=PRIVATE")
    result = pubmed.fetch_pubmed_papers(7, reference_time="2026-04-07T12:00:00Z")
    assert result == [] and result.outcome == "failed" and not result.completed
    assert result.errors == [{"stage": "pubmed.search", "error_type": "RuntimeError"}]
    assert "PRIVATE" not in json.dumps(result.diagnostics())
    assert result.diagnostics()["acquisition"]["routes"][0]["coverage_status"] == "incomplete"
    fetch.assert_not_called()

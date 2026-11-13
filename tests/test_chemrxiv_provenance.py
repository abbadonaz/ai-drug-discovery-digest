"""Deterministic route and additive metadata regression tests; no live transport."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from digest_core.cache import JsonSourceCache
from digest_core.models import PaperRecord, PipelineSettings
from sources import chemrxiv
from sources.acquisition import ProviderItems
from sources.cache_policy import production_cache_policies
from sources.chemrxiv_metadata import ChemRxivObservation, plain_text
from sources.dates import PublicationWindow
from sources.retrieval import LiteratureRetriever, PaperSource


NOW = datetime(2026, 4, 7, 12, tzinfo=timezone.utc)
EMPTY = '<rss version="2.0"><channel/></rss>'


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("Live network prohibited in ChemRxiv provenance tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def feed(extra="", *, abstract=True):
    return ('<rss version="2.0"><channel><item><title>Molecular docking</title>'
            '<link>https://chemrxiv.org/paper</link>'
            + ('<description>Virtual screening for drug discovery.</description>' if abstract else '')
            + '<pubDate>Mon, 06 Apr 2026 12:00:00 GMT</pubDate>' + extra + '</item></channel></rss>')


def item(**updates):
    return {"title": ["Docking benchmark for ligand design"], "URL": "https://chemrxiv.org/paper",
            "published": {"date-parts": [[2026, 4, 6]]}, **updates}


def setup_routes(monkeypatch, primary, crossref, cambridge=EMPTY):
    calls = []
    def supply(name, value):
        calls.append(name)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(chemrxiv, "_fetch_feed_xml", lambda url:
                        supply("rss", primary) if url == chemrxiv.CHEMRXIV_RSS else supply("cambridge", cambridge))
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: supply("crossref", crossref))
    return calls


@pytest.mark.parametrize("primary,crossref,cambridge,route,order,health", [
    (feed(), [], EMPTY, "chemrxiv.rss", ["rss"], "success"),
    (requests.HTTPError(response=SimpleNamespace(status_code=403)), [item()], EMPTY,
     "chemrxiv.crossref", ["rss", "crossref"], "partial"),
    (EMPTY, [item()], EMPTY, "chemrxiv.crossref", ["rss", "crossref"], "success"),
    (EMPTY, [], feed(), "chemrxiv.cambridge", ["rss", "crossref", "cambridge"], "success"),
    (requests.Timeout("PRIVATE"), requests.Timeout("PRIVATE"), requests.Timeout("PRIVATE"),
     None, ["rss", "crossref", "cambridge"], "failed"),
])
def test_route_attribution_and_order(monkeypatch, primary, crossref, cambridge, route, order, health):
    calls = setup_routes(monkeypatch, primary, crossref, cambridge)
    result = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)
    assert calls == order and result.outcome == health
    assert result.diagnostics()["acquisition"]["successful_route"] == route
    assert all(paper["retrieval_route"] == route for paper in result)
    assert "PRIVATE" not in json.dumps(result.diagnostics())
    if health == "partial":
        assert result.errors == [{"stage": "chemrxiv.rss", "error_type": "HTTPError", "http_status": 403}]


def test_no_eligible_primary_still_falls_back(monkeypatch):
    old = feed().replace("06 Apr 2026", "06 Apr 2024")
    calls = setup_routes(monkeypatch, old, [item()])
    result = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)
    assert calls == ["rss", "crossref"] and len(result) == 1
    assert result.date_rejections == {"before_window": 1}
    assert result[0]["retrieval_route"] == "chemrxiv.crossref"


def test_partial_rss_preserves_health_and_missing_abstract_skip(monkeypatch):
    entries = [dict(title="Molecular docking", summary="Virtual screening for drug discovery.",
                    link="https://chemrxiv.org/paper", published="2026-04-06"),
               dict(title="Molecular docking", summary="", link="https://chemrxiv.org/other")]
    monkeypatch.setattr(chemrxiv.feedparser, "parse", lambda _: SimpleNamespace(
        version="rss20", entries=entries, bozo=True, bozo_exception=ValueError("PRIVATE")))
    calls = setup_routes(monkeypatch, "fixture", [])
    result = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)
    assert len(result) == 1 and result.outcome == "partial" and calls == ["rss"]
    observation = result.diagnostics()["acquisition"]["routes"][0]
    assert observation["metadata_skips"] == {"missing_abstract": 1}
    assert observation["fetched_records"] == 2 and observation["accepted_records"] == 1


@pytest.mark.parametrize("value,expected", [
    ("<p>H<sub>2</sub>O and IC<sub>50</sub> &lt; 5 µM.</p><p>p &gt; 0.05</p>",
     "H2O and IC50 < 5 µM. p > 0.05"),
    ("<jats:p>mo<b>le</b>cular &amp; QSAR</jats:p>", "molecular & QSAR"),
    ('<img src=x onerror="SECRET()">Drug discovery<!-- comment -->', "Drug discovery"),
    ("x < 0.5 and y > 2; ΔG = −7", "x < 0.5 and y > 2; ΔG = −7"),
    ("&lt;literal&gt; &amp; scientific text", "<literal> & scientific text"),
    ("<h3>Binding affinity</h3><table><tr><th>IC<sub>50</sub></th>"
     "<td>5 &micro;M</td></tr></table><p>n = 3</p>", "Binding affinity IC50 5 \u00b5M n = 3"),
    ("<jats:sec><jats:title>Docking</jats:title><jats:p>QSAR</jats:p></jats:sec>",
     "Docking QSAR"),
])
def test_html_text_preserves_scientific_content(value, expected):
    assert plain_text(value) == expected


def test_crossref_html_and_title_fallback_metadata(monkeypatch):
    records = [item(title=["<b>Docking benchmark</b> for ligand design"],
                    abstract="<jats:p>Virtual screening of H<sub>2</sub>O; p &gt; 0.05.</jats:p>"),
               item(title=["<b>Docking benchmark</b> for ligand design"])]
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: records)
    result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    assert len(result) == 2
    assert result[0]["title"] == "Docking benchmark for ligand design"
    assert result[0]["abstract"] == "Virtual screening of H2O; p > 0.05."
    assert result[0]["abstract_source"] == "provider" and not result[0]["abstract_missing"]
    assert result[1]["abstract"] == result[1]["title"]
    assert result[1]["abstract_missing"] and result[1]["abstract_source"] == "title_fallback"
    assert result.diagnostics()["acquisition"]["routes"][0]["metadata_quality"] == {
        "missing_doi": 2, "missing_abstract": 1, "title_fallback": 1}


@pytest.mark.parametrize("doi,expected,status", [
    ("10.26434/chemrxiv.123.v1", "10.26434/chemrxiv.123.v1", None),
    ("https://doi.org/10.26434/ABC.v2", "10.26434/ABC.v2", None),
    ("doi:10.26434/fixture", "10.26434/fixture", None),
    (None, None, "missing"), ("not a DOI", None, "malformed"),
    ({"bad": "metadata"}, None, "malformed"),
])
def test_explicit_doi_does_not_affect_acceptance(monkeypatch, doi, expected, status):
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: [item(DOI=doi)])
    result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    assert len(result) == 1 and result[0].get("doi") == expected and result[0].get("doi_status") == status


def test_explicit_versions_not_merged_or_inferred(monkeypatch):
    records = [item(DOI=f"10.26434/fixture.v{v}", preprint_id="provider-123", version=v,
                    version_id=f"release-{v}") for v in (1, 2)] + [item()]
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: records)
    result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    assert len(result) == 3
    assert [(p["doi"], p["version"], p["version_id"]) for p in result[:2]] == [
        (f"10.26434/fixture.v{v}", str(v), f"release-{v}") for v in (1, 2)]
    assert result[0]["preprint_id"] == "provider-123"
    assert not {"doi", "version", "version_id", "preprint_id"}.intersection(result[2])


def test_rss_explicit_identifier_metadata():
    xml = feed('<guid>urn:chemrxiv:provider-123:v2</guid><doi>10.26434/fixture.v2</doi>'
               '<preprint_id>provider-123</preprint_id><version>2</version><version_id>release-2</version_id>')
    paper = chemrxiv._parse_feed_entries(xml, 7, reference_time=NOW)[0]
    assert paper["source_identifier"] == "urn:chemrxiv:provider-123:v2"
    assert (paper["doi"], paper["preprint_id"], paper["version"], paper["version_id"]) == (
        "10.26434/fixture.v2", "provider-123", "2", "release-2")


@pytest.mark.parametrize("tag,value", [
    ("dc:identifier", "doi:10.26434/fixture.v1"), ("prism:doi", "10.26434/fixture.v1")])
def test_namespaced_rss_doi(tag, value):
    xml = feed(f'<{tag}>{value}</{tag}>').replace('<rss version="2.0">',
        '<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">')
    assert chemrxiv._parse_feed_entries(xml, 7, reference_time=NOW)[0]["doi"] == "10.26434/fixture.v1"


def test_html_normalization_does_not_expand_lexical_acceptance(monkeypatch):
    # Clean text would match, but the historical gate did not. Cleanup must not
    # silently expand eligibility even when markup splits a scientific keyword.
    title = "mo<b>le</b>cular docking"
    abstract = "mo<b>le</b>cular design"
    assert chemrxiv.keyword_match(plain_text(f"{title} {abstract}"))
    assert not chemrxiv.keyword_match(f"{chemrxiv._strip_html(title)} {chemrxiv._strip_html(abstract)}")
    monkeypatch.setattr(chemrxiv.feedparser, "parse", lambda _: SimpleNamespace(
        version="rss20", bozo=False, entries=[dict(title=title, summary=abstract,
            link="https://chemrxiv.org/paper", published="2026-04-06")]))
    result = chemrxiv._parse_feed_entries("fixture", 7, reference_time=NOW)
    assert not result and result.diagnostics()["acquisition"]["routes"][0]["gate_skips"] == {"topic_mismatch": 1}


@pytest.mark.parametrize("published,reason", [
    ({}, "missing"), ({"date-parts": [[2026, 4]]}, "malformed"),
    ({"date-parts": [[2026, 2, 30]]}, "malformed"),
    ({"date-parts": [[2026, 4, 8]]}, "after_window"),
])
def test_date_policy_unchanged(monkeypatch, published, reason):
    monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: [item(
        published=published, posted={"date-parts": [[2026, 4, 6]]})])
    result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    assert not result and result.date_rejections == {reason: 1}


@pytest.mark.parametrize("total,count,truncated,coverage", [
    (501, 1, True, "incomplete"), (200, 200, False, "complete"),
    (None, 200, True, "unknown"), (None, 1, False, "unknown"), (0, 0, False, "complete"),
])
def test_provider_totals_and_existing_cap(monkeypatch, total, count, truncated, coverage):
    records = [item(URL=f"https://chemrxiv.org/paper/{i}") for i in range(count)]
    def response(*args, params, **kwargs):
        offset, rows = params["offset"], params["rows"]
        return Mock(json=lambda: {"message": {"items": records[offset:offset + rows], "total-results": total}})
    session = Mock(get=Mock(side_effect=response))
    monkeypatch.setattr(chemrxiv, "_make_session", lambda: session)
    result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    assert session.get.call_count == (4 if count == 200 else 1)
    assert session.get.call_args_list[0].kwargs["params"] == {
        "filter": "from-pub-date:2026-03-31,until-pub-date:2026-04-07,prefix:10.26434", "rows": 50,
        "offset": 0, "sort": "published", "order": "desc"}
    observation = result.diagnostics()["acquisition"]["routes"][0]
    assert observation["provider_total"] == total and observation["record_limit"] == 200
    assert observation["potential_truncation"] is truncated and observation["coverage_status"] == coverage


def test_diagnostics_bounded_and_safe():
    observation = ChemRxivObservation("chemrxiv.crossref", metadata_quality={
        "missing_doi": 3, "PRIVATE user@example.org": 100, "title_fallback": 2**64})
    serialized = json.dumps(observation.to_dict())
    assert "PRIVATE" not in serialized and "@" not in serialized
    assert observation.to_dict()["metadata_quality"] == {"missing_doi": 3}
    assert len(serialized) < 1800


def test_additive_fields_survive_schema_and_signed_cache(monkeypatch, tmp_path):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr("digest_core.cache.datetime", FixedDatetime)
    setup_routes(monkeypatch, EMPTY, [item(DOI="10.26434/fixture", version=2)])
    paper = chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW)[0]
    normalized = PaperRecord.model_validate(paper).to_dict()
    assert {key: normalized.get(key) for key in paper} == paper
    policies = production_cache_policies(PipelineSettings())
    policy = policies["chemrxiv"]
    window = PublicationWindow.recent(7, NOW)
    signature = policy.signature(window, 7, "ChemRxiv")
    old = replace(policy, acquisition={k: v for k, v in policy.acquisition.items() if k != "metadata_version"})
    cache = JsonSourceCache(tmp_path)
    cache.set("chemrxiv", [normalized], compatibility_signature=signature)
    assert cache.get("chemrxiv", 24, compatibility_signature=signature).value == [normalized]
    assert cache.get("chemrxiv", 24, compatibility_signature=old.signature(window, 7, "ChemRxiv")) is None


@pytest.mark.parametrize("route", ["chemrxiv.rss", "chemrxiv.crossref"])
def test_block_markup_preserved_in_adapter_output(monkeypatch, route):
    title = "<h3>Molecular docking</h3><h4>benchmark</h4>"
    abstract = "<p>Virtual screening</p><table><tr><th>IC<sub>50</sub></th><td>5 &micro;M</td></tr></table>"
    if route == "chemrxiv.rss":
        monkeypatch.setattr(chemrxiv.feedparser, "parse", lambda _: SimpleNamespace(
            version="rss20", bozo=False, entries=[dict(title=title, summary=abstract,
                link="https://chemrxiv.org/paper", published="2026-04-06")]))
        result = chemrxiv._parse_feed_entries("fixture", 7, reference_time=NOW)
    else:
        monkeypatch.setattr(chemrxiv, "_fetch_crossref_items", lambda *a, **k: [
            item(title=[title], abstract=abstract)])
        result = chemrxiv._parse_crossref_entries(7, reference_time=NOW)
    assert len(result) == 1
    assert result[0]["title"] == "Molecular docking benchmark"
    assert result[0]["abstract"] == "Virtual screening IC50 5 \u00b5M"
    assert result[0]["retrieval_route"] == route


def test_fallback_provenance_reaches_health_and_partial_is_not_cached(monkeypatch, tmp_path):
    failure = requests.HTTPError(response=SimpleNamespace(status_code=403))
    calls = setup_routes(monkeypatch, failure, ProviderItems(
        [item(DOI="10.26434/fixture.v2", version=2)], provider_total=501, requested_records=200))
    cache = JsonSourceCache(tmp_path)
    policy = production_cache_policies(PipelineSettings())["chemrxiv"]
    retriever = LiteratureRetriever([PaperSource("ChemRxiv",
        lambda: chemrxiv.fetch_chemrxiv_papers(7, reference_time=NOW), cache_policy=policy)],
        cache=cache, reference_time=NOW, retry_attempts=1)
    papers = retriever.fetch_all()
    report = retriever.last_report
    source = report["sources"][0]
    assert calls == ["rss", "crossref"]
    assert report["outcome"] == source["outcome"] == "partial"
    assert source["errors"] == [{"stage": "chemrxiv.rss", "error_type": "HTTPError", "http_status": 403}]
    assert source["acquisition"]["successful_route"] == papers[0]["retrieval_route"] == "chemrxiv.crossref"
    route = source["acquisition"]["routes"][1]
    assert (route["provider_total"], route["record_limit"], route["accepted_records"]) == (501, 200, 1)
    assert route["potential_truncation"] is True
    assert papers[0]["doi"] == "10.26434/fixture.v2" and papers[0]["version"] == "2"
    assert not (tmp_path / "chemrxiv.json").exists()

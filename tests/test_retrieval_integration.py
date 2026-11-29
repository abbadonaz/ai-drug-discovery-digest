"""Phase 3.4A: real pipeline wiring with synthetic offline transports."""
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import socket

import pytest

from digest_core.models import PaperRecord
from digest_core.publication import verify_manifest
from pipeline import deduplication
from sources import arxiv
from sources.retrieval import PaperSource
from triage import filtering

from retrieval_integration_support import (
    FIXTURES, NOW, binary_metrics, evaluate_relevance, freeze_hash_backend,
    install_transports, load_relevance, load_scenarios, make_pipeline, make_retriever,
)


@pytest.fixture(autouse=True)
def offline_determinism(monkeypatch):
    attempts = []
    def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Phase 3.4A prohibits live network access")
    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket.socket, "sendto"), (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(obj, name, blocked)
    freeze_hash_backend(monkeypatch)
    yield
    filtering.get_interest_embedding.cache_clear()
    assert not attempts, "A provider attempted actual networking instead of the fixture transport"


def scenario(ident):
    return next(s for s in load_scenarios() if s["id"] == ident)


def sources(report):
    return {source["source"]: source for source in report["sources"]}


def crossref(report):
    return next(route for route in sources(report)["ChemRxiv"]["acquisition"]["routes"]
                if route["route"] == "chemrxiv.crossref")


@pytest.mark.parametrize("case", load_scenarios(), ids=lambda s: s["id"])
def test_all_provider_acquisition_to_published_candidate_flow(case, tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, case)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DIGEST_RUN_ID", "phase34a-" + case["id"])
    Path("data").mkdir()
    Path("data/paper_archive.json").write_text(json.dumps({"https://example.invalid/arxiv/seen": True}))
    r = make_retriever(tmp_path / "cache")
    result = make_pipeline(r).run()
    report = result.retrieval
    assert report == r.last_report
    assert report["outcome"] == case["expected_health"]
    assert set(sources(report)) == {"arXiv", "PubMed", "ChemRxiv"}
    assert sum(source["paper_count"] for source in report["sources"]) == result.fetched_count
    if case["expected_health"] in {"failed", "empty"}:
        assert result.status == ("failed" if case["expected_health"] == "failed" else "no_publication")
        assert result.filtered_count == result.featured_count == 0
        assert not Path("docs/publication.json").exists()
        return
    assert result.status == "published" and result.featured_count > 0
    raw = json.loads(Path("data/raw_papers.json").read_text(encoding="utf-8"))
    filtered = json.loads(Path("data/filtered_papers.json").read_text(encoding="utf-8"))
    clustered = json.loads(Path("data/clustered_papers.json").read_text(encoding="utf-8"))
    summaries = json.loads(Path("data/summaries.json").read_text(encoding="utf-8"))
    assert len(raw) == result.new_count == result.fetched_count - 1  # exact archive URL gate
    assert "https://example.invalid/arxiv/seen" not in {p["url"] for p in raw}
    assert all(PaperRecord.model_validate(p) for p in raw)
    assert all(p["published"].endswith("+00:00") for p in raw)
    assert len(filtered) == result.filtered_count == len(clustered)
    assert all("cluster_id" in p and "selection_score" in p for p in clustered)
    assert "https://example.invalid/arxiv/irrelevant" not in {p["url"] for p in filtered}
    assert result.featured_count <= 12 and result.brief_count <= 13
    assert len(summaries) == result.featured_count + result.brief_count
    assert all(p["generation_mode"] in {"extractive_fallback", "not_generated"} for p in summaries)
    manifest = verify_manifest("docs/publication.json", "phase34a-" + case["id"])
    assert manifest["metadata"]["retrieval"] == report
    assert all(p["url"] in deduplication.load_archive() for p in summaries)
    if case["chemrxiv"] in {"crossref", "later_failure", "cap"}:
        assert all(p["retrieval_route"] == "chemrxiv.crossref" for p in raw if p["source"] == "chemrxiv")
    if case["id"] == "rss_403_crossref":
        chem = [p for p in raw if p["source"] == "chemrxiv"]
        assert [p["version"] for p in chem] == ["1", "2"]
        assert chem[1]["abstract_missing"] and chem[1]["abstract_source"] == "title_fallback"
    if case["id"] == "date_and_metadata":
        assert report["date_rejected_count"] == 5
        assert sources(report)["PubMed"]["acquisition"]["routes"][0]["metadata_skips"] == {"missing_abstract": 1}
    assert trace["pubmed_search"][0]["datetype"] == "pdat"


def test_crossref_cap_and_failure_have_different_coverage_health(tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, scenario("cap_truncation"))
    r = make_retriever(tmp_path / "cap")
    assert len(r.fetch_all()) == 203
    capped = crossref(r.last_report)
    params = [c["params"] for c in trace["chemrxiv"] if c["params"] is not None]
    assert [p["offset"] for p in params] == [0, 50, 100, 150]
    assert sum(p["rows"] for p in params) == 200
    assert capped["provider_total"] == 201 and capped["accepted_records"] == 200
    assert capped["coverage_status"] == "incomplete" and capped["completed"] is True
    assert capped["pagination"]["truncated_by_cap"] is True
    assert capped["pagination"]["incomplete_due_to_failure"] is False
    assert sources(r.last_report)["ChemRxiv"]["outcome"] == "success"

    trace = install_transports(monkeypatch, scenario("later_crossref_failure"))
    r = make_retriever(tmp_path / "failure")
    assert len(r.fetch_all()) == 53
    failed = crossref(r.last_report)
    assert failed["accepted_records"] == 50 and failed["completed"] is False
    assert failed["pagination"]["truncated_by_cap"] is False
    assert failed["pagination"]["incomplete_due_to_failure"] is True
    assert sources(r.last_report)["ChemRxiv"]["outcome"] == "partial"
    assert not any(c["url"] == "https://www.cambridge.org/engage/rss/coe" for c in trace["chemrxiv"])


def test_successful_cache_reuse_retains_normalized_metadata_without_requests(tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, scenario("healthy"))
    r = make_retriever(tmp_path / "cache")
    first = r.fetch_all()
    before = {key: len(values) for key, values in trace.items()}
    second = r.fetch_all()
    assert first == second
    assert before == {key: len(values) for key, values in trace.items()}
    assert all(s["outcome"] == "cached" and s["cache_usage"] == "fresh" for s in r.last_report["sources"])
    assert all("acquisition" not in s for s in r.last_report["sources"])
    chem = next(p for p in second if p["source"] == "chemrxiv")
    assert chem["retrieval_route"] == "chemrxiv.rss" and chem["version"] == "1"


def test_cached_pipeline_rebuild_keeps_health_and_archive_semantics(tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, scenario("healthy"))
    monkeypatch.chdir(tmp_path)
    Path("data").mkdir()
    Path("data/paper_archive.json").write_text(json.dumps({"https://example.invalid/arxiv/irrelevant": True}))
    r = make_retriever(tmp_path / "cache")
    first = make_pipeline(r).run()
    calls = {key: len(values) for key, values in trace.items()}
    second = make_pipeline(r).run()
    assert first.status == second.status == "published"
    assert second.new_count == 0 and second.filtered_count == first.filtered_count
    assert second.retrieval["outcome"] == "success"
    assert all(s["cache_usage"] == "fresh" for s in second.retrieval["sources"])
    assert calls == {key: len(values) for key, values in trace.items()}


def test_changed_exact_window_misses_cache_for_all_sources(tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, scenario("healthy"))
    r = make_retriever(tmp_path / "cache")
    r.fetch_all()
    r.reference_time = NOW + timedelta(hours=1)
    r.fetch_all()
    assert len(trace["arxiv"]) == len(trace["pubmed_search"]) == len(trace["chemrxiv"]) == 2
    assert all(s["cache_usage"] == "none" for s in r.last_report["sources"])


def test_new_only_batch_keeps_rejected_candidate_unpublished_on_cached_rerun(tmp_path, monkeypatch):
    """A fresh cached source must not weaken scientific eligibility."""
    install_transports(monkeypatch, scenario("healthy"))
    monkeypatch.chdir(tmp_path)
    r = make_retriever(tmp_path / "cache")
    first = make_pipeline(r).run()
    first_selected = json.loads(Path("data/filtered_papers.json").read_text(encoding="utf-8"))
    assert all("traffic" not in p["title"].lower() for p in first_selected)
    publication = Path("docs/publication.json").read_bytes()
    archive = Path(deduplication.ARCHIVE_FILE).read_bytes()
    second = make_pipeline(r).run()
    assert first.retrieval["outcome"] == second.retrieval["outcome"] == "success"
    assert all(s["cache_usage"] == "fresh" for s in second.retrieval["sources"])
    assert second.status == "no_publication" and second.new_count == 1
    assert second.filtered_count == second.featured_count == second.brief_count == 0
    assert Path("docs/publication.json").read_bytes() == publication
    assert Path(deduplication.ARCHIVE_FILE).read_bytes() == archive
    assert "https://example.invalid/arxiv/irrelevant" not in deduplication.load_archive()


def test_two_record_cached_rerun_cannot_relax_eligibility(tmp_path, monkeypatch):
    """Minimal protection: real cache, archive split and filter; no publication."""
    monkeypatch.chdir(tmp_path)
    cases = {c["id"]: c["paper"] for c in load_relevance()["cases"]}
    # Use a strong existing fixture and the explicitly irrelevant traffic control.
    strong = {**cases["arch-08"], "published": NOW.isoformat()}
    traffic = {**cases["syn-traffic"], "published": NOW.isoformat()}
    calls = []
    def fetch(*args, **kwargs):
        calls.append(True)
        return [strong, traffic]
    r = make_retriever(tmp_path / "cache")
    original = r.sources[0]
    r.sources = [PaperSource(original.name, fetch, original.cache_key,
                            original.accepts_window, original.cache_policy)]
    pipeline = make_pipeline(r)
    first_input, first_new = pipeline._select_papers_to_process(r.fetch_all())
    first = filtering.filter_relevant_papers(first_input)
    assert first_new == 2 and [p["url"] for p in first] == [strong["url"]]
    Path("data").mkdir()
    Path(deduplication.ARCHIVE_FILE).write_text(json.dumps(deduplication.archive_with_seen(first)))
    second_input, second_new = pipeline._select_papers_to_process(r.fetch_all())
    second = filtering.filter_relevant_papers(second_input)
    assert len(calls) == 1 and r.last_report["sources"][0]["cache_usage"] == "fresh"
    assert r.last_report["outcome"] == "success" and second_new == 1
    assert [p["url"] for p in second_input] == [traffic["url"]]
    assert second == []


def test_stale_fallback_is_degraded_not_an_outage_or_fresh_success(tmp_path, monkeypatch):
    install_transports(monkeypatch, scenario("healthy"))
    r = make_retriever(tmp_path / "cache")
    first = r.fetch_all()
    r.cache_ttl_hours = -1
    install_transports(monkeypatch, scenario("all_failed"))
    assert r.fetch_all() == first
    assert r.last_report["outcome"] == "partial"
    assert all(s["cache_usage"] == "stale" and s["outcome"] == "cached" and not s["completed"]
               and s["errors"] for s in r.last_report["sources"])


def test_partial_chemrxiv_does_not_overwrite_healthy_snapshot(tmp_path, monkeypatch):
    install_transports(monkeypatch, scenario("healthy"))
    r = make_retriever(tmp_path / "cache")
    r.fetch_all()
    snapshot = (tmp_path / "cache/chemrxiv.json").read_bytes()
    r.cache_ttl_hours = -1
    install_transports(monkeypatch, scenario("later_crossref_failure"))
    papers = r.fetch_all()
    assert len([p for p in papers if p["source"] == "chemrxiv"]) == 50
    assert (tmp_path / "cache/chemrxiv.json").read_bytes() == snapshot


def test_deduplication_is_archive_url_membership_not_within_batch_identity(tmp_path, monkeypatch):
    install_transports(monkeypatch, scenario("healthy"))
    original = arxiv.arxiv.Client.results
    def duplicate(self, search):
        for paper in original(self, search):
            if paper.entry_id.endswith("/seen"):
                paper.entry_id = "https://pubmed.ncbi.nlm.nih.gov/1/"
            yield paper
    monkeypatch.setattr(arxiv.arxiv.Client, "results", duplicate)
    monkeypatch.chdir(tmp_path)
    r = make_retriever(tmp_path / "cache")
    raw, count = make_pipeline(r)._select_papers_to_process(r.fetch_all())
    assert count == len(raw) == 4
    assert sum(p["url"] == "https://pubmed.ncbi.nlm.nih.gov/1/" for p in raw) == 2


def test_schema_rejection_is_validation_not_filtering_or_transport(tmp_path, monkeypatch):
    install_transports(monkeypatch, scenario("healthy"))
    original = arxiv.arxiv.Client.results
    def invalid(self, search):
        for paper in original(self, search):
            if paper.entry_id.endswith("/seen"):
                paper.entry_id = "not-a-url"
            yield paper
    monkeypatch.setattr(arxiv.arxiv.Client, "results", invalid)
    r = make_retriever(tmp_path / "cache")
    assert len(r.fetch_all()) == 3
    source = sources(r.last_report)["arXiv"]
    assert source["validation_rejected_count"] == 1 and source["outcome"] == "partial"
    assert source["errors"] == [{"stage": "source.validation", "error_type": "InvalidRecord"}]


def test_all_source_outer_retries_are_bounded_and_do_not_publish(tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, scenario("all_failed"))
    monkeypatch.setattr("digest_core.cache.time.sleep", lambda _: None)
    r = make_retriever(tmp_path / "cache", retries=2)
    assert r.fetch_all() == [] and r.last_report["outcome"] == "failed"
    assert len(trace["arxiv"]) == len(trace["pubmed_search"]) == 2
    assert len(trace["chemrxiv"]) == 6


def test_relevance_fixture_labels_and_archived_text_are_bound():
    fixture = load_relevance()
    assert fixture["baseline_commit"] == "544e236fd63f2353d4e323b6516d1b737f2f7081"
    cases = fixture["cases"]
    assert len(cases) == len({c["id"] for c in cases}) == len({c["paper"]["url"] for c in cases}) == 22
    assert {label: sum(c["label"] == label for c in cases) for label in ("relevant", "irrelevant", "borderline")} == {
        "relevant": 9, "irrelevant": 7, "borderline": 6}
    assert fixture["annotation_revision"] == 2
    correction = fixture["annotation_history"][-1]
    assert correction["status"] == "frozen"
    assert correction["corrections"][0]["id"] == "arch-13"
    assert correction["corrections"][0]["previous_label"] == "irrelevant"
    assert next(c for c in cases if c["id"] == "arch-13")["label"] == "borderline"
    for case in cases:
        assert case["rationale"]
        if case["kind"] == "archived_record":
            payload = json.dumps(case["paper"], sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
            assert hashlib.sha256(payload).hexdigest() == case["origin"]["record_sha256"]
        else:
            assert case["paper"]["url"].startswith("https://example.invalid/")


def test_relevance_baseline_is_repeatable_and_exposes_stage_denominators():
    cases = load_relevance()["cases"]
    first = evaluate_relevance(cases)
    second = evaluate_relevance(cases)
    assert first == second
    metrics = first["filtered_metrics"]
    assert metrics["tp"] + metrics["fn"] == 9
    assert metrics["fp"] + metrics["tn"] == 7
    assert first["featured_count"] <= 12
    assert set(first["featured_ids"]).issubset(first["filtered_order"])
    assert set(first["relevant_lost_at_featured_budget"]).issubset(first["filtered_order"])


def test_negative_only_batch_keeps_known_guarded_fallback_limit_visible(monkeypatch):
    from retrieval_integration_support import freeze_historical_relevance_backend
    freeze_historical_relevance_backend(monkeypatch)
    cases = [c for c in load_relevance()["cases"] if c["id"] in {"arch-04", "syn-traffic", "syn-biomarker"}]
    result = evaluate_relevance(cases)
    # JIT-Agent passes the preexisting guarded fallback's semantic condition.
    # Fixing that labeled false positive requires a separate eligibility change.
    assert result["fallback_activated"] and result["filtered_count"] == 1
    assert result["filtered_metrics"]["false_positive_ids"] == ["arch-04"]
    assert result["filtered_metrics"]["tp"] == result["filtered_metrics"]["fn"] == 0
    assert result["filtered_metrics"]["recall"] is None


def test_metric_math_excludes_borderline_and_keeps_empty_denominators_unknown():
    cases = [{"id": "yes", "label": "relevant"}, {"id": "no", "label": "irrelevant"},
             {"id": "maybe", "label": "borderline"}]
    assert binary_metrics(cases, {"yes", "no", "maybe"})["precision"] == .5
    assert binary_metrics(cases, {"yes", "maybe"})["recall"] == 1
    assert binary_metrics(cases, set())["precision"] is None
    assert binary_metrics([], set())["recall"] is None

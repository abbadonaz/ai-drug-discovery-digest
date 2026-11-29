"""Scientific eligibility safety without changing retrieval, scores or labels."""
import json
import logging
from pathlib import Path
import socket

import pytest

from digest_core.models import PipelineSettings
from digest_core.publication import verify_manifest
from pipeline import deduplication
from retrieval_integration_support import (
    evaluate_relevance, freeze_hash_backend, install_transports, load_relevance,
    load_scenarios, make_pipeline, make_retriever,
)
from triage import clustering, filtering


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    attempts = []
    def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Selection safety tests prohibit network access")
    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket.socket, "sendto"), (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(obj, name, blocked)
    freeze_hash_backend(monkeypatch)
    yield
    filtering.get_interest_embedding.cache_clear()
    assert attempts == []


def papers(*ids):
    cases = {c["id"]: c["paper"] for c in load_relevance()["cases"]}
    return [dict(cases[ident]) for ident in ids]


@pytest.mark.parametrize("update", [
    {"clearly_irrelevant": True}, {"weak_match": True},
    {"generic_biomedical_match": True}, {"topic_precision_passed": False},
    {"has_domain_signal": False, "positive_score": 0, "topic_total_score": 0, "semantic_score": .17},
])
def test_every_scientific_rejection_gate_is_required_even_for_fallback(update):
    scored = dict(clearly_irrelevant=False, weak_match=False, generic_biomedical_match=False,
                  topic_precision_passed=True, has_domain_signal=True, positive_score=4,
                  topic_total_score=3, semantic_score=.3)
    assert filtering.is_scientifically_eligible(scored)
    assert not filtering.is_scientifically_eligible({**scored, **update})


def test_eligible_low_ranked_protein_model_keeps_legitimate_fallback(caplog):
    low = papers("arch-15")
    with caplog.at_level(logging.INFO, logger="triage.filtering"):
        result = filtering.filter_relevant_papers(low)
    assert [p["url"] for p in result] == [low[0]["url"]]
    assert result[0]["scientific_eligible"]
    assert "Filter fallback activated" in caplog.text
    assert filtering.is_scientifically_eligible(result[0])


def test_few_strict_matches_are_not_padded_with_rejected_or_low_ranked_papers():
    strong, low, rejected = papers("arch-08", "arch-15", "syn-traffic")
    result = filtering.filter_relevant_papers([strong, low, rejected])
    assert [p["url"] for p in result] == [strong["url"]]
    assert result[0]["scientific_eligible"]


def test_rejected_only_pool_stays_empty_through_clustering_and_allocation(tmp_path):
    filtered = filtering.filter_relevant_papers(papers("syn-traffic", "syn-biomarker"))
    clustered, selected = clustering.cluster_and_select_papers(filtered, PipelineSettings())
    pipeline = make_pipeline(make_retriever(tmp_path / "cache"))
    assert filtered == clustered == selected == []
    assert pipeline.evidence_pipeline.prepare(selected) == ([], [])


def test_repeated_cached_reruns_preserve_published_bytes_and_leave_rejected_unseen(tmp_path, monkeypatch):
    trace = install_transports(monkeypatch, load_scenarios()[0])
    monkeypatch.chdir(tmp_path)
    retriever = make_retriever(tmp_path / "cache")
    pipeline = make_pipeline(retriever)
    first = pipeline.run()
    assert first.status == "published" and first.featured_count == 3 and first.brief_count == 0
    assert {p["source"] for p in json.loads(Path("data/filtered_papers.json").read_text())} == {
        "arxiv", "pubmed", "chemrxiv"}
    calls = {name: len(values) for name, values in trace.items()}
    # Preserve every manifest artifact, not just the archive or index.
    paths = [p for p in Path("data").glob("*.json")] + [p for p in Path("docs").rglob("*") if p.is_file()]
    snapshots = {p: p.read_bytes() for p in paths}
    for _ in range(3):
        result = pipeline.run()
        assert result.status == "no_publication" and result.new_count == 1
        assert result.filtered_count == result.featured_count == result.brief_count == 0
        assert result.retrieval["outcome"] == "success"
        assert all(s["cache_usage"] == "fresh" for s in result.retrieval["sources"])
        assert {name: len(values) for name, values in trace.items()} == calls
        assert all(p.read_bytes() == contents for p, contents in snapshots.items())
        assert "https://example.invalid/arxiv/irrelevant" not in deduplication.load_archive()


def test_seen_eligible_candidates_follow_existing_archive_policy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("data").mkdir()
    strong, rejected = papers("arch-08", "syn-traffic")
    Path(deduplication.ARCHIVE_FILE).write_text(json.dumps({strong["url"]: True}))
    pipeline = make_pipeline(make_retriever(tmp_path / "cache"), PipelineSettings(process_all_when_no_new=False))
    new, count = pipeline._select_papers_to_process([strong, rejected])
    assert count == 1 and [p["url"] for p in new] == [rejected["url"]]
    assert filtering.filter_relevant_papers(new) == []
    assert pipeline._select_papers_to_process([strong]) == ([], 0)
    # The explicit all-seen rebuild remains supported; it still runs eligibility.
    rebuild = make_pipeline(pipeline.retriever, PipelineSettings(process_all_when_no_new=True))
    seen, count = rebuild._select_papers_to_process([strong])
    assert count == 0 and filtering.filter_relevant_papers(seen)[0]["url"] == strong["url"]
    Path(deduplication.ARCHIVE_FILE).write_text(json.dumps({rejected["url"]: True}))
    seen, count = rebuild._select_papers_to_process([rejected])
    assert count == 0 and filtering.filter_relevant_papers(seen) == []


def test_low_ranked_is_not_a_sticky_scientific_rejection(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("data").mkdir()
    strong, low, rejected = papers("arch-08", "arch-15", "syn-traffic")
    first = filtering.filter_relevant_papers([strong, low, rejected])
    assert [p["url"] for p in first] == [strong["url"]]
    Path(deduplication.ARCHIVE_FILE).write_text(json.dumps(deduplication.archive_with_seen(first)))
    pipeline = make_pipeline(make_retriever(tmp_path / "cache"))
    new, count = pipeline._select_papers_to_process([strong, low, rejected])
    assert count == 2
    second = filtering.filter_relevant_papers(new)
    assert [p["url"] for p in second] == [low["url"]]
    assert second[0]["scientific_eligible"]


@pytest.mark.parametrize("featured_cap,brief_cap", [(12, 13), (1, 13), (1, 0)])
def test_underfilled_sections_never_exceed_eligible_pool(tmp_path, monkeypatch, featured_cap, brief_cap):
    install_transports(monkeypatch, load_scenarios()[0])
    monkeypatch.chdir(tmp_path)
    settings = PipelineSettings(max_featured_papers=featured_cap, max_brief_papers=brief_cap)
    result = make_pipeline(make_retriever(tmp_path / "cache"), settings).run()
    assert result.status == "published" and result.filtered_count == 3
    assert result.featured_count == min(3, featured_cap)
    assert result.brief_count == min(3 - result.featured_count, brief_cap)
    summaries = json.loads(Path("data/summaries.json").read_text())
    assert all("traffic" not in p["title"].lower() for p in summaries)
    assert len(deduplication.load_archive()) == len(summaries)
    verify_manifest("docs/publication.json", result.run_id)


def test_diversity_and_capacity_exclusions_do_not_become_scientific_rejections(tmp_path):
    filtered = filtering.filter_relevant_papers([c["paper"] for c in load_relevance()["cases"]])
    settings = PipelineSettings(max_featured_papers=2, max_brief_papers=1)
    clustered, candidates = clustering.cluster_and_select_papers(filtered, settings)
    representatives = clustering.select_cluster_representatives(clustered, settings)
    assert 0 < len(representatives) <= 2 < len(filtered)
    assert {p["url"] for p in candidates} == {p["url"] for p in filtered}
    assert all(p["scientific_eligible"] for p in candidates)
    # Nonrepresentatives remain eligible in the tail; capacity does not archive them.
    assert {p["url"] for p in filtered} - {p["url"] for p in representatives}
    featured, brief = make_pipeline(make_retriever(tmp_path / "cache"), settings).evidence_pipeline.prepare(candidates)
    assert len(featured) == 2 and len(brief) == 1
    assert len(candidates) - len(featured) - len(brief) == len(filtered) - 3
    assert all(p["scientific_eligible"] for p in featured)


def test_identical_frozen_batches_have_identical_candidate_identities_and_scores():
    cases = load_relevance()["cases"]
    first = evaluate_relevance(cases)
    assert evaluate_relevance(cases) == first
    filtered = filtering.filter_relevant_papers([c["paper"] for c in cases])
    assert all(p["scientific_eligible"] and filtering.is_scientifically_eligible(p) for p in filtered)

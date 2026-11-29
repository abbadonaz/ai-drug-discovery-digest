"""Phase 3.5A fixtures retained as Phase 3.5B publication-safety regressions.

Negative controls now assert safe behavior; historical 3.5A results are frozen.
All papers, evidence and model replies are synthetic.
"""
import json
import re
import socket

import pytest

from digest_core.models import PipelineSettings
from pipeline import deduplication
from triage import filtering
from digest_acceptance_support import (
    BAD_NARRATIVE, ROOT, UNRELATED_URL, artifacts, inspect_publication, load_fixture, prepare_case,
)
from retrieval_integration_support import evaluate_relevance, freeze_historical_relevance_backend, load_relevance
from triage.interest_profile import load_profile


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    attempts = []
    def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Offline digest acceptance prohibits network access")
    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket.socket, "sendto"), (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(obj, name, blocked)
    yield
    filtering.get_interest_embedding.cache_clear()
    assert not attempts


@pytest.mark.parametrize("personalized", [False, True], ids=["legacy", "personalized"])
@pytest.mark.parametrize("scenario", load_fixture()["scenarios"])
def test_end_to_end_scenario_matrix(scenario, tmp_path, monkeypatch, personalized):
    case = prepare_case(tmp_path, monkeypatch, scenario)
    if personalized:
        case.pipeline.interest_profile = load_profile(ROOT / "config/research_interests.json")
    result = case.pipeline.run()
    if scenario in {"all_empty", "all_failed", "insufficient_evidence", "all_rejected"}:
        assert result.status == ("failed" if scenario == "all_failed" else "no_publication")
        assert not artifacts(tmp_path)
        assert not case.generation_calls
        return
    assert result.status == "published"
    audit = inspect_publication(tmp_path, result)
    assert audit["manifest_health_equal"]
    if personalized:
        assert (tmp_path / "docs/library.html").is_file()
        library = json.loads((tmp_path / "docs/research_library.json").read_text(encoding="utf-8"))
        assert len(library["papers"]) == len(audit["summaries"])
        assert all("personal_relevance" in p for p in audit["summaries"])
        assert all(p.get("analysis_depth") == "extended_v1" for p in audit["summaries"] if not p.get("brief"))
        ranked = json.loads((tmp_path / "data/clustered_papers.json").read_text(encoding="utf-8"))
        assert all("irrelevant" not in p["url"] for p in ranked)
        assert [p["url"] for p in audit["summaries"] if not p.get("brief")] == [p["url"] for p in ranked if p["url"] in {s["url"] for s in audit["summaries"] if not s.get("brief")}]
    assert not audit["unresolved_citations"]
    assert not audit["wrong_paper_citations"]
    assert not audit["unsafe_link_schemes"]
    assert len(audit["summaries"]) == result.featured_count + result.brief_count
    assert all(p["url"] in deduplication.load_archive() for p in audit["summaries"])
    assert all("irrelevant" not in p["url"] for p in audit["summaries"])
    if scenario in {"healthy", "arxiv_partial", "rss_crossref_fallback", "date_and_metadata", "generation_failure"}:
        assert not audit["not_verbatim_fixture_sections"]
    if scenario == "healthy":
        assert result.featured_count == 3 and result.brief_count == 0
        assert audit["citation_count"] > 0
        for paper in audit["summaries"]:
            assert paper["evidence_mode"] == "pdf_full_text"
            assert all(p["page_start"] in {1, 2} for p in paper["selected_evidence"] if p["source_type"] == "pdf")
            assert "Fictional bibliography" not in json.dumps(paper["selected_evidence"])
            saved = next(p for p in json.loads((tmp_path / "data/paper_sentences.json").read_text()) if p["url"] == paper["url"])
            for passage in paper["selected_evidence"]:
                if passage["source_type"] == "pdf":
                    span = saved["document"]["text"][passage["start"]:passage["end"]]
                    assert re.sub(r"\s+", " ", span).strip() == passage["text"]
            expected_dataset = "SolToy-A" if "/arxiv/" in paper["url"] else "AdmetToy-B" if "pubmed" in paper["url"] else "DesignToy-C"
            assert expected_dataset in paper["scientific_sections"]["quantitative_findings"]["text"]
            assert paper["url"] in audit["parsed"].links
            assert all(claim["support_status"] == "unverified" for claim in paper["provenance"])
    if scenario == "date_and_metadata":
        assert result.retrieval["date_rejected_count"] == 5
    if scenario == "abstract_only":
        paper = next(p for p in audit["summaries"] if "pubmed" in p["url"])
        assert paper["evidence_mode"] == "abstract_only"
        assert all(p["page_start"] is None and p["source_type"] == "abstract" for p in paper["selected_evidence"])
        assert paper["scientific_sections"]["quantitative_findings"]["passage_ids"] == []
    if scenario in {"arxiv_partial", "rss_crossref_fallback", "cambridge_fallback", "later_crossref_failure"}:
        assert result.retrieval["outcome"] == "partial"
    if scenario in {"cap_truncation", "later_crossref_failure"}:
        chem = next(s for s in result.retrieval["sources"] if s["source"] == "ChemRxiv")
        route = next(r for r in chem["acquisition"]["routes"] if r["route"] == "chemrxiv.crossref")
        assert route["pagination"]["truncated_by_cap"] == (scenario == "cap_truncation")
        assert route["pagination"]["incomplete_due_to_failure"] == (scenario == "later_crossref_failure")
        assert (route["accepted_records"], route["provider_total"]) == ((200, 201) if scenario == "cap_truncation" else (50, 60))
        assert result.featured_count == 12 and result.brief_count == 13
    if scenario == "brief_fallback":
        assert (result.featured_count, result.brief_count) == (2, 1)
        assert all("pubmed" not in p.get("paper_url", "") for p in case.generation_calls)
    if scenario == "generation_failure":
        assert all(p["generation_mode"] == "extractive_fallback" for p in audit["summaries"])
    if scenario == "unknown_citation":
        assert "FOREIGN-PAPER-PASSAGE" not in json.dumps(audit["summaries"])
    if scenario == "new_number":
        assert "9999" not in json.dumps([p["scientific_sections"] for p in audit["summaries"]])
    if scenario == "unsafe_links":
        assert "INJECTED_SCRIPT" not in " ".join(audit["parsed"].script_data)
        assert "INJECTED_HANDLER" not in " ".join(audit["parsed"].handlers)
    if scenario == "unsupported_narrative":
        assert BAD_NARRATIVE not in audit["post"]
        assert "Editorial reading guide" in audit["post"]
        assert all(call["kind"] != "narrative" for call in case.generation_calls)
    if scenario == "reversed_comparison":
        assert not audit["not_verbatim_fixture_sections"]
        assert all("random forest achieved" not in p["scientific_sections"]["quantitative_findings"]["text"] for p in audit["summaries"])
        assert all("quantitative_findings" in p["replaced_sections"] for p in audit["summaries"])
    if scenario == "unrelated_https_reference":
        assert UNRELATED_URL not in audit["parsed"].links
    if scenario == "duplicate_work":
        titles = [p["title"] for p in audit["summaries"]]
        assert len(titles) == len(set(titles))
        assert (result.filtered_count, result.featured_count) == (4, 3)
        paper = next(p for p in audit["summaries"] if "pubmed" in p["url"])
        assert {p["source"] for p in paper["source_records"]} == {"pubmed", "chemrxiv"}
        assert "https://example.invalid/crossref/0" in deduplication.load_archive()
        assert not audit["duplicate_html_ids"]


def test_cached_rejected_candidate_does_not_reenter_or_change_publication(tmp_path, monkeypatch):
    case = prepare_case(tmp_path, monkeypatch)
    first = case.pipeline.run()
    before = artifacts(tmp_path)
    transport_calls = {k: len(v) for k, v in case.trace.items()}
    generation_calls = len(case.generation_calls)
    second = case.pipeline.run()
    assert first.status == "published" and second.status == "no_publication"
    assert second.new_count == 1 and second.filtered_count == 0
    assert artifacts(tmp_path) == before
    assert transport_calls == {k: len(v) for k, v in case.trace.items()}
    assert len(case.generation_calls) == generation_calls
    assert all(s["outcome"] == "cached" for s in second.retrieval["sources"])


@pytest.mark.parametrize("rebuild", [False, True])
def test_all_seen_cache_policy_preserves_candidate_identity(tmp_path, monkeypatch, rebuild):
    case = prepare_case(tmp_path, monkeypatch, include_irrelevant=False,
        settings=PipelineSettings(process_all_when_no_new=rebuild))
    first = case.pipeline.run()
    before = artifacts(tmp_path)
    calls = {k: len(v) for k, v in case.trace.items()}
    second = case.pipeline.run()
    assert first.status == "published" and second.new_count == 0
    assert calls == {k: len(v) for k, v in case.trace.items()}
    assert second.status == ("published" if rebuild else "no_publication")
    if rebuild:
        assert artifacts(tmp_path)["data/summaries.json"] == before["data/summaries.json"]
        assert artifacts(tmp_path)[first.weekly_post] == before[first.weekly_post]
        assert inspect_publication(tmp_path, second)["manifest_health_equal"]
    else:
        assert artifacts(tmp_path) == before


def test_identical_fresh_replays_are_byte_identical(tmp_path, monkeypatch):
    snapshots = []
    for name in ("first", "second"):
        with monkeypatch.context() as patch:
            folder = tmp_path / name
            case = prepare_case(folder, patch)
            assert case.pipeline.run().status == "published"
            snapshots.append(artifacts(folder))
    assert snapshots[0] == snapshots[1]


@pytest.mark.parametrize('personalized', [False, True])
def test_publication_failure_rolls_back_archive_and_outputs(tmp_path, monkeypatch, personalized):
    case = prepare_case(tmp_path, monkeypatch, include_irrelevant=False)
    if personalized:
        case.pipeline.interest_profile = load_profile(ROOT / 'config/research_interests.json')
    assert case.pipeline.run().status == "published"
    before = artifacts(tmp_path)
    from digest_core import atomic
    original = atomic.os.replace
    failures = []
    def fail_once(source, destination):
        if str(destination).replace("\\", "/").endswith("/archive.html") and not failures:
            failures.append(True)
            raise OSError("Synthetic publication replacement failure")
        return original(source, destination)
    monkeypatch.setattr(atomic.os, "replace", fail_once)
    with pytest.raises(OSError, match="Synthetic publication"):
        case.pipeline.run()
    assert failures and artifacts(tmp_path) == before


def test_frozen_relevance_decisions_and_identities_match_phase34d(monkeypatch):
    freeze_historical_relevance_backend(monkeypatch)
    expected = json.loads((ROOT / "tests/fixtures/retrieval/frozen-selection.json").read_text(encoding="utf-8"))
    assert evaluate_relevance(load_relevance()["cases"]) == expected

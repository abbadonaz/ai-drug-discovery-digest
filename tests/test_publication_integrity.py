"""Phase 3.5B: explicit identity and conservative source-attribution policy."""
import copy
import json
import socket

import pytest

from digest_core.models import PipelineSettings
from evidence.pipeline import make_brief_record
from pipeline import deduplication
from summarization import narrative, scientific_summary
from web.publishing import DigestPublisher
from digest_core.models import PipelinePaths
from digest_acceptance_support import artifacts, inspect_publication, prepare_case, freeze_clock
from retrieval_integration_support import freeze_hash_backend


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    attempts = []
    def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Publication integrity tests prohibit networking")
    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket.socket, "sendto"), (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(obj, name, blocked)
    freeze_hash_backend(monkeypatch)
    yield
    assert not attempts


@pytest.mark.parametrize("value", ["10.1234/ABC.v1", " 10.1234/abc.V1 ", "DOI: 10.1234/abc.v1",
    "https://doi.org/10.1234/ABC.v1", "http://dx.doi.org/10.1234/abc.v1",
    "https://DOI.ORG/10.1234%2Fabc.v1", "10.1234/abc%2Ev1"])
def test_explicit_doi_format_variants(value):
    assert deduplication.normalize_doi(value) == "10.1234/abc.v1"


@pytest.mark.parametrize("value", [None, "", False, [], "bad-doi", "10.12/a", "10.1234/a b",
    "https://example.org/10.1234/a", "https://doi.org.evil/10.1234/a", "https://u:p@doi.org/10.1234/a",
    "https://doi.org/10.1234/a?different=1", "10.1234/a%00b"])
def test_missing_malformed_and_nonresolver_metadata_are_not_identity(value):
    assert deduplication.normalize_doi(value) is None


def papers():
    return [{"title": "Same title", "url": "https://example.invalid/a", "source": "arxiv", "doi": "DOI: 10.1234/ABC.v1"},
            {"title": "Same title", "url": "https://example.invalid/b", "source": "pubmed", "doi": "https://doi.org/10.1234/abc.v1"},
            {"title": "Same title", "url": "https://example.invalid/c", "source": "chemrxiv", "DOI": "10.1234/abc.v2", "version": "2"},
            {"title": "Same title", "url": "https://example.invalid/no-doi", "source": "arxiv"},
            {"title": "Same title", "url": "https://example.invalid/malformed", "source": "pubmed", "doi": "invalid"}]


def test_stable_grouping_does_not_mutate_sources_or_merge_titles_or_versions():
    original = papers()
    saved = copy.deepcopy(original)
    result = deduplication.deduplicate_papers(original)
    assert original == saved
    assert [p["url"] for p in result] == [p["url"] for p in original if not p["url"].endswith("/b")]
    assert result[0]["doi"] == "10.1234/abc.v1"
    assert {p["source"] for p in result[0]["source_records"]} == {"arxiv", "pubmed"}
    assert deduplication.deduplicate_papers(result) == result


def test_conflicting_explicit_versions_for_one_doi_fail_closed():
    a, b = papers()[:2]
    with pytest.raises(ValueError, match="Conflicting explicit versions"):
        deduplication.deduplicate_papers([{**a, "version": "1"}, {**b, "version": "2"}])


def test_legacy_archive_preserves_old_urls_and_marks_only_published_aliases(tmp_path, monkeypatch):
    path = tmp_path / "history.json"
    path.write_text(json.dumps({"https://old.example/paper": True}))
    monkeypatch.setattr(deduplication, "ARCHIVE_FILE", str(path))
    grouped = deduplication.deduplicate_papers(papers())
    prepared = deduplication.archive_with_seen(grouped[:1])
    assert prepared == {"https://old.example/paper": True, "https://example.invalid/a": True, "https://example.invalid/b": True}
    assert json.loads(path.read_text()) == {"https://old.example/paper": True}
    deduplication.save_archive(prepared)
    new, seen = deduplication.split_new_and_seen_papers(papers())
    assert [p["url"] for p in seen] == ["https://example.invalid/a", "https://example.invalid/b"]
    assert len(new) == 3
    assert make_brief_record(grouped[0])["source_records"] == grouped[0]["source_records"]


@pytest.mark.parametrize("claim", [
    "The graph model achieved RMSE 1.2 and the random forest achieved RMSE 1.0 log mol/L.",
    "The graph model outperforms every baseline.",
    "The graph model demonstrated superior molecular predictions.",
    "The prediction proves measured biological activity.",
    "No experimental assay was performed.",
    "The model performed better by 0.2.",
])
def test_generated_interpretations_are_replaced_by_full_source_not_word_overlap(claim):
    source = ("Graph model RMSE decreased from 1.2 to 1.0 log mol/L versus a random forest baseline. "
              "No improvement occurred on the secondary task. Predictions are not measured biological activity.")
    sections, issues = scientific_summary.source_bound_sections(
        {"quantitative_findings": {"text": claim, "passage_ids": ["P1"]}},
        [{"passage_id": "P1", "text": source}])
    assert sections["quantitative_findings"] == {"text": "Source passage (unverified): " + source, "passage_ids": ["P1"]}
    assert issues == [{"section": "quantitative_findings", "reason": "unverified_generated_claim_replaced_with_source"}]


def test_supported_source_results_speculation_and_qualifications_remain_attributed():
    sources = ["The graph model improved test RMSE from 1.2 to 1.0 log mol/L; no gain occurred on the secondary task.",
               "We speculate that improved prediction could aid future assays; no assay was performed."]
    evidence = [{"passage_id": "P1", "text": sources[0]}, {"passage_id": "P2", "text": sources[1]}]
    entries = {"quantitative_findings": {"text": sources[0], "passage_ids": ["P1"]},
               "relevance": {"text": sources[1], "passage_ids": ["P2"]},
               "validation": {"text": scientific_summary.NOT_ESTABLISHED, "passage_ids": []}}
    sections, issues = scientific_summary.source_bound_sections(entries, evidence)
    assert not issues
    assert sections["quantitative_findings"]["text"].endswith(sources[0])
    assert sections["relevance"]["text"].endswith(sources[1])
    assert sections["validation"] == entries["validation"]


@pytest.mark.parametrize("response", ["These compounds cure cancer in humans.", "All models outperform docking.", "No assay confirms any model."])
def test_editorial_scientific_assertions_are_not_generated(monkeypatch, response):
    calls = []
    monkeypatch.setattr(narrative, "chat_with_model_fallbacks", lambda *a, **k: calls.append(True) or response)
    result = narrative.generate_weekly_narrative([{"tldr": "An unverified source-specific claim."}])
    assert result.startswith("Editorial reading guide:")
    assert response not in result and not calls


@pytest.mark.parametrize("brief_first", [False, True])
def test_publisher_deduplicates_across_sections_preferring_featured(tmp_path, monkeypatch, brief_first):
    monkeypatch.chdir(tmp_path)
    freeze_clock(monkeypatch)
    a, b = papers()[:2]
    featured = {**a, "tldr": "Source text.", "generation_mode": "extractive_fallback"}
    brief = {**b, "brief": True, "generation_mode": "not_generated"}
    summaries = [brief, featured] if brief_first else [featured, brief]
    publisher = DigestPublisher(PipelinePaths())
    publisher.ensure_dirs()
    publisher.publish(summaries, "Editorial framing only.", run_id="integrity-test")
    saved = json.loads((tmp_path / "data/summaries.json").read_text())
    assert len(saved) == 1 and saved[0]["url"] == a["url"] and not saved[0].get("brief")
    assert len(saved[0]["source_records"]) == 2


@pytest.mark.parametrize("featured_limit", [1, 12])
def test_duplicate_cached_rerun_and_underfilled_digest_preserve_identity(tmp_path, monkeypatch, featured_limit):
    case = prepare_case(tmp_path, monkeypatch, "duplicate_work", include_irrelevant=False,
        settings=PipelineSettings(process_all_when_no_new=False, max_featured_papers=featured_limit))
    first = case.pipeline.run()
    inspected = inspect_publication(tmp_path, first)
    assert first.featured_count == min(featured_limit, 3) and first.brief_count == 3 - min(featured_limit, 3)
    assert len({p.get("doi_identity") for p in inspected["summaries"] if p.get("doi_identity")}) == 2
    before = artifacts(tmp_path)
    second = case.pipeline.run()
    assert second.new_count == 0 and second.status == "no_publication"
    assert artifacts(tmp_path) == before


def test_arxiv_explicit_sdk_doi_reaches_shared_identity(tmp_path, monkeypatch):
    case = prepare_case(tmp_path, monkeypatch)
    from sources import arxiv
    original = arxiv.arxiv.Client.results
    def results(self, search):
        for paper in original(self, search):
            paper.doi = "https://doi.org/10.1234/EXPLICIT"
            yield paper
    monkeypatch.setattr(arxiv.arxiv.Client, "results", results)
    papers = arxiv.fetch_arxiv_papers(7, reference_time=case.pipeline.retriever.reference_time)
    assert deduplication.deduplicate_papers(papers)[0]["doi_identity"] == "10.1234/explicit"

from pathlib import Path

import pytest

from triage.interest_profile import load_profile, personalize, select_diverse, matches
from evaluation.personalized import ranking_metrics


def test_profile_and_bounded_multilabel_scores():
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/research_interests.json")
    papers = [{"title": "Conformal prediction and active learning", "abstract": "Predictive uncertainty in molecular design", "url": "a"}]
    result = personalize(papers, profile, encoder=lambda texts: [[1, 0] for _ in texts], backend="hashed")[0]
    assert "Uncertainty & calibration" in result["interest_tags"]
    assert "Active learning & DMTA" in result["interest_tags"]
    assert all(0 <= v <= 1 for v in result["interest_scores"].values())
    assert "personal_relevance" not in papers[0]


def test_soft_diversity_keeps_all_candidates():
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/research_interests.json")
    papers = [{"url": "a", "personal_relevance": .9, "interest_group": "core", "interest_tags": ["x"]},
              {"url": "b", "personal_relevance": .89, "interest_group": "core", "interest_tags": ["x"]},
              {"url": "c", "personal_relevance": .85, "interest_group": "future", "interest_tags": ["y"]}]
    assert [p["url"] for p in select_diverse(papers, profile, 2)] == ["a", "c", "b"]


def test_boundary_and_metrics():
    assert not matches("del", "model")
    assert matches("del", "DEL screening")
    assert ranking_metrics(["a", "b"], {"a": 3, "b": 0}, 2)["ndcg_at_k"] == pytest.approx(1)


def test_hash_collision_does_not_create_interest_match():
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/research_interests.json")
    paper = {"title": "Crystal morphology", "abstract": "Unrelated text", "url": "a", "relevance_score": .3}
    result = personalize([paper], profile, encoder=lambda texts: [[1, 0] for _ in texts], backend="hashed")[0]
    assert result["personal_relevance"] == 0
    assert result["interest_tags"] == []


def test_diversity_cannot_jump_relevance_window():
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/research_interests.json")
    papers = [{"url": "a", "personal_relevance": .9, "hybrid_relevance": .9, "interest_group": "core", "interest_tags": ["x"]},
              {"url": "b", "personal_relevance": .8, "hybrid_relevance": .8, "interest_group": "core", "interest_tags": ["x"]},
              {"url": "c", "personal_relevance": .2, "hybrid_relevance": .2, "interest_group": "future", "interest_tags": ["y"]}]
    assert [p["url"] for p in select_diverse(papers, profile, 2)] == ["a", "b", "c"]


def test_transfer_is_deprioritized_with_equal_signals():
    profile = load_profile(Path(__file__).resolve().parents[1] / "config/research_interests.json")
    papers = [{"url": "a", "title": "Active learning for drug discovery", "abstract": "", "relevance_score": 1},
              {"url": "b", "title": "Active learning for battery electrolytes", "abstract": "", "relevance_score": 1}]
    ranked = personalize(papers, profile, encoder=lambda texts: [[1,0] for _ in texts], backend="hashed")
    assert [p["scope_class"] for p in ranked] == ["direct", "transfer"]
    assert ranked[0]["hybrid_relevance"] > ranked[1]["hybrid_relevance"]

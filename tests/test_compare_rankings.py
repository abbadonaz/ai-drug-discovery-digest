import json
from pathlib import Path
from triage import embeddings, filtering
from triage.interest_profile import load_profile
from evaluation.compare_rankings import compare

ROOT = Path(__file__).resolve().parents[1]


def test_comparison_uses_archived_annotations_and_common_eligibility(monkeypatch):
    monkeypatch.setattr(embeddings, "get_embedding_model", lambda: None)
    filtering.get_interest_embedding.cache_clear()
    try:
        cases = json.loads((ROOT / "tests/fixtures/retrieval/relevance-baseline.json").read_text())["cases"]
        labels = json.loads((ROOT / "tests/fixtures/retrieval/personal-relevance-v1.json").read_text())["annotations"]
        profile = load_profile(ROOT / "config/research_interests.json")
        assert len(labels) == 18
        assert all(a["rationale"] for a in labels)
        assert {a["id"] for a in labels} == {c["id"] for c in cases if c["kind"] == "archived_record"}
        result = compare(cases, labels, profile)
        assert result == compare(cases, labels, profile)
        assert set(result["legacy"]["order"]) == set(result["personalized"]["order"]) == set(result["eligible_ids"])
        assert all(0 <= mode["metrics"]["5"]["ndcg_at_k"] <= 1 for mode in (result["legacy"], result["personalized"]))
    finally:
        filtering.get_interest_embedding.cache_clear()

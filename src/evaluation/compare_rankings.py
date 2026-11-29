"""Compare selection on the same candidate pool and frozen provisional judgments."""
import argparse
import json
from pathlib import Path

from digest_core.models import PipelineSettings, PaperRecord
from triage import embeddings, filtering
from triage.clustering import cluster_and_select_papers
from triage.interest_profile import load_profile, personalize, select_diverse, personalize_v1, select_diverse_v1
from dataclasses import replace
from evaluation.personalized import ranking_metrics
from pipeline.deduplication import deduplicate_papers


def compare(cases, annotations, profile, *, budget=6):
    if budget < 1:
        raise ValueError("Budget must be positive")
    by_id = {case["id"]: case for case in cases}
    grades = {a["id"]: a["grade"] for a in annotations}
    if len(by_id) != len(cases) or len(grades) != len(annotations) or not grades.keys() <= by_id.keys():
        raise ValueError("Duplicate or unknown annotation identity")
    papers = [PaperRecord.model_validate({**c["paper"], "fixture_id": c["id"]}).to_dict()
              for c in cases if c["id"] in grades]
    labels = {p["url"]: grades[p["fixture_id"]] for p in papers}
    eligible = deduplicate_papers(filtering.filter_relevant_papers(papers))
    _, legacy = cluster_and_select_papers(eligible, PipelineSettings(max_featured_papers=budget))
    v1 = replace(profile, version=1, diversity_penalty=.2)
    original = select_diverse_v1(personalize_v1(legacy, v1), v1, budget)
    v2 = replace(profile, version=2, diversity_window=.12)
    hybrid = select_diverse(personalize(legacy, v2), v2, budget)
    personalized = select_diverse(personalize(legacy, profile), profile, budget)
    assert {p['url'] for p in original} == {p['url'] for p in legacy}
    if {p["url"] for p in legacy} != {p["url"] for p in personalized}:
        raise AssertionError("Personalization changed the eligible candidate set")
    def report(order):
        urls = [p["url"] for p in order]
        return {
            "metrics": {str(k): ranking_metrics(urls, labels, k) for k in sorted({5, budget, 10})},
            "featured": [{"id": p["fixture_id"], "title": p["title"], "grade": labels[p["url"]]} for p in order[:budget]],
            "order": [p["fixture_id"] for p in order],
        }
    return {"annotated_count": len(papers), "eligible_count": len(eligible), "featured_budget": budget,
            "eligible_ids": [p["fixture_id"] for p in eligible],
            "relevant_rejected": [p["fixture_id"] for p in papers if labels[p["url"]] >= 2 and p["url"] not in {q["url"] for q in eligible}],
            "legacy": report(legacy), "personalized_v1": report(original), "personalized_v2": report(hybrid), "personalized": report(personalized)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=Path("tests/fixtures/retrieval/relevance-baseline.json"))
    parser.add_argument("--annotations", type=Path, default=Path("tests/fixtures/retrieval/personal-relevance-v1.json"))
    parser.add_argument("--profile", type=Path, default=Path("config/research_interests.json"))
    parser.add_argument("--backend", choices=("hashed", "minilm"), default="hashed")
    parser.add_argument("--budget", type=int, default=6)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.backend == "hashed":
        # Use the exact production fallback, not an approximation or test score.
        embeddings.get_embedding_model = lambda: None
    elif embeddings.get_embedding_model() is None:
        raise RuntimeError("Local MiniLM model not available")
    filtering.get_interest_embedding.cache_clear()
    cases = json.loads(args.fixture.read_text(encoding="utf-8"))["cases"]
    annotations = json.loads(args.annotations.read_text(encoding="utf-8"))
    profile = load_profile(args.profile)
    report = compare(cases, annotations["annotations"], profile, budget=args.budget)
    report.update(backend=args.backend, profile_version=profile.version,
                  annotation_status=annotations["annotation_status"], comparison="Pre-evidence featured selection; shared current eligibility gate; not historical end-to-end summary ranking.")
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()

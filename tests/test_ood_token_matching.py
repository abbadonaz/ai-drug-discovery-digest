"""Narrow topic matching: preserve scientific OOD uses, reject word fragments."""
import json
import socket

import pytest

from retrieval_integration_support import FIXTURES, freeze_hash_backend, load_relevance
from triage import filtering, taxonomy, topics


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    attempts = []
    def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("OOD regressions prohibit network access")
    for obj, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                      (socket.socket, "sendto"), (socket, "create_connection"), (socket, "getaddrinfo")):
        monkeypatch.setattr(obj, name, blocked)
    freeze_hash_backend(monkeypatch)
    yield
    filtering.get_interest_embedding.cache_clear()
    assert not attempts


@pytest.mark.parametrize("text", [
    "OOD", "ood", "oOd", "OODs", "ood-generalization", "OOD-aware", "OOD–robust",
    "OOD—robust", "(OOD)", "{OOD}", "IID/OOD", "OOD's", "OOD\nvalidation",
    "out-of-distribution", "Out-of-Distribution", "distribution shift",
])
@pytest.mark.parametrize("field,weight", [("title", 3), ("abstract", 2)])
def test_supported_scientific_expressions_keep_existing_topic_weights(text, field, weight):
    paper = {"title": "", "abstract": "", field: text}
    assert topics.score_topics(paper)["Uncertainty Quantification"] == weight
    assert topics.classify_topic(paper) == "Uncertainty Quantification"


@pytest.mark.parametrize("text", [
    "food", "foods", "understood", "poorly understood", "good", "goods", "blood",
    "wood", "hardwood", "hood", "mood", "childhood", "likelihood", "neighbourhood",
    "noodles", "preOOD", "OOD2", "OODness", "foo_ood", "ood_score", "αood", "oodβ",
])
@pytest.mark.parametrize("field", ["title", "abstract"])
def test_ood_word_fragments_are_not_uncertainty_evidence(text, field):
    assert topics.score_topics({"title": "", "abstract": "", field: text})["Uncertainty Quantification"] == 0


def test_false_title_hit_does_not_hide_real_abstract_hit():
    assert topics.score_topics({"title": "Food", "abstract": "OOD"})["Uncertainty Quantification"] == 2
    assert topics.score_topics({"title": "OOD", "abstract": "OOD OOD"})["Uncertainty Quantification"] == 3


def test_all_non_ood_terms_keep_substring_behavior():
    for terms in taxonomy.TOPIC_KEYWORDS.values():
        for term in terms:
            if term != "ood":
                for text in (term, "prefix" + term + "suffix", "nothing here"):
                    assert topics._matches_topic_keyword(term, text) == (term in text)
    # A broad word-boundary rewrite would incorrectly remove this existing signal.
    assert topics.score_topics({"abstract": "biomolecular dynamics"})["Computational Chemistry"] == 1


def test_frozen_records_can_only_lose_the_false_ood_topic_contribution(monkeypatch):
    matcher = topics._matches_topic_keyword
    challenge = json.loads((FIXTURES / "generalization-challenge.json").read_text(encoding="utf-8"))
    for case in load_relevance()["cases"] + challenge["cases"]:
        paper = case["paper"]
        after = topics.score_topics(paper)
        with monkeypatch.context() as patch:
            patch.setattr(topics, "_matches_topic_keyword", lambda term, text: term in text)
            before = topics.score_topics(paper)
        for topic in before:
            if topic != "Uncertainty Quantification":
                assert after[topic] == before[topic]
        title, abstract = paper["title"].lower(), paper["abstract"].lower()
        old_ood = 3 if "ood" in title else 2 if "ood" in abstract else 0
        new_ood = 3 if matcher("ood", title) else 2 if matcher("ood", abstract) else 0
        assert before["Uncertainty Quantification"] - after["Uncertainty Quantification"] == old_ood - new_ood


def test_corrected_lithium_record_remains_eligible_but_no_longer_strict(monkeypatch):
    paper = next(c["paper"] for c in load_relevance()["cases"] if c["id"] == "arch-35")
    scores = topics.score_topics(paper)
    assert scores["Uncertainty Quantification"] == 0 and scores["Computational Chemistry"] == 1
    assert topics.classify_topic(paper) == "Computational Chemistry"
    # Existing guarded fallback still accepts eligible low-ranked modeling work.
    selected = filtering.filter_relevant_papers([paper])
    assert len(selected) == 1 and selected[0]["scientific_eligible"]
    assert selected[0]["topic"] == "Computational Chemistry"

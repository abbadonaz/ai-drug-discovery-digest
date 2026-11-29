from dataclasses import replace
from triage.interest_profile import load_profile, personalize, select_diverse
from triage.methodological_contribution import assess_contribution
from web.research_library import merge_library
from web.digest import generate_digest_html


def test_generalizable_method_beats_routine_application():
    papers = [
        {"url": "https://example.org/method", "title": "Self-supervised molecular representation learning",
         "abstract": "We introduce a new encoder evaluated across multiple datasets and tasks.", "relevance_score": .5},
        {"url": "https://example.org/application", "title": "Virtual screening against a kinase",
         "abstract": "We applied an existing predictive model to identify potential inhibitors.", "relevance_score": 3.0},
    ]
    profile = replace(load_profile(), version=3)
    ranked = select_diverse(personalize(papers, profile, encoder=lambda texts: [[1, 0] for _ in texts], backend="hashed"), profile, 1)
    assert ranked[0]["url"] == papers[0]["url"]
    assert ranked[0]["contribution_type"] == "method_development"
    assert ranked[1]["contribution_type"] == "routine_application"


def test_benchmark_word_does_not_establish_method_contribution():
    paper = {"title": "Virtual screening against a kinase",
             "abstract": "We applied a predictive model using a benchmark to identify potential inhibitors."}
    assert assess_contribution(paper)["contribution_type"] == "routine_application"


def test_public_tags_do_not_expose_private_profile():
    paper = {"title": "A study", "url": "https://example.org/a", "topic": "QSAR & ADMET",
             "interest_tags": ["PRIVATE-PROFILE-SENTINEL"], "tldr": "Source text"}
    library = merge_library({"papers": {}}, [paper], "2026-11-29")
    assert next(iter(library["papers"].values()))["tags"] == ["QSAR & ADMET"]
    assert "PRIVATE-PROFILE-SENTINEL" not in generate_digest_html([paper], "")

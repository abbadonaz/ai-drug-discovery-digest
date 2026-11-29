"""Deterministic numeric support checks shared by both generation providers."""
import copy
import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from summarization import providers, scientific_summary as scientific
from summarization.ollama_client import ChatText


KOLTA_FINDINGS = (
    "KolTa ranks first by mean full-budget AULC on Drug (0.738) and ILThermo (0.748), "
    "and second on NIST (0.444) and DiffMix (0.836). Across paired comparisons, it wins "
    "75/78 against seven comparator strategies (80/87 overall), with median gains of "
    "+0.031 to +0.265 and Holm-adjusted p ≤ 0.039. Against GP-Greedy, KolTa is higher "
    "in 5/9 pairs but not significant (Holm-adjusted p=0.50 sign test; p=0.18 Wilcoxon)."
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network prohibited")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def response(text):
    sections = {key: {"text": scientific.NOT_ESTABLISHED, "passage_ids": []}
                for key in scientific.SECTIONS}
    sections["quantitative_findings"] = {"text": text, "passage_ids": ["P1"]}
    return json.dumps(sections)


@pytest.mark.parametrize("word,value", list(scientific.CARDINAL_VALUES.items()))
def test_all_cardinals_normalize_like_digits(word, value):
    assert scientific.numbers(word.upper()) == scientific.numbers(value)


@pytest.mark.parametrize("text", ["someone", "fivefold", "twentyone", "one_dataset", "Pfive", "twenty-one"])
def test_embedded_or_hyphenated_number_words_are_not_standalone(text):
    assert scientific.numbers(text) == set()


def test_existing_numeric_formats_are_preserved():
    assert scientific.numbers("−0.50 to +0.265; p ≤ 0.039; 75%; 1,000; 1e-3; 2–4") == {
        "-0.5", "0.265", "0.039", "75", "1E+3", "0.001", "2", "4"}
    assert scientific.quantities("75% and 5 nM") == {("75", "%"), ("5", "nM")}


def test_kolta_saved_findings_retained_without_rewriting_or_changing_citations():
    fixture = Path(__file__).parent / "fixtures/scientific/kolta-provider-paper.json"
    evidence = json.loads(fixture.read_text(encoding="utf-8"))["passages"]
    raw = json.loads(response(KOLTA_FINDINGS))
    entry = raw["quantitative_findings"]
    entry["passage_ids"] = ["P5bf056f56e75c18c4840"]
    sections, issues = scientific.validate_sections(json.dumps(raw), evidence)
    assert issues == []
    assert sections["quantitative_findings"] == entry


@pytest.mark.parametrize("claim,source,accepted", [
    ("Higher in 5/9 pairs.", "Higher in five of nine pairs.", True),
    ("Higher in five of nine pairs.", "Higher in 5/9 pairs.", True),
    ("Wins 75/78 comparisons.", "Wins 75 of 78 comparisons.", True),
    ("Higher in 6/9 pairs.", "Higher in five of nine pairs.", False),
    ("Higher in six of nine pairs.", "Higher in 5/9 pairs.", False),
    ("AULC is 0.739.", "AULC is 0.738.", False),
    ("The test reports p=0.01.", "The test reports p=0.50.", False),
    ("The dataset has 1200 molecules.", "The dataset has 1000 molecules.", False),
    ("The dataset has six molecules.", "The dataset has five molecules.", False),
    ("The rate is 76%.", "The rate is 75%.", False),
    ("Affinity is -5 nM.", "Affinity is 5 nM.", False),
])
def test_support_remains_citation_bound(claim, source, accepted):
    # Even an exact match in uncited evidence cannot supply the missing value.
    evidence = [{"passage_id": "P1", "text": source},
                {"passage_id": "P2", "text": claim}]
    sections, issues = scientific.validate_sections(response(claim), evidence)
    entry = sections["quantitative_findings"]
    assert (entry["text"] == claim) is accepted
    assert bool(issues) is not accepted
    assert entry["passage_ids"] == (["P1"] if accepted else [])


@pytest.mark.parametrize("claim,accepted", [("Higher in 5/9 pairs.", True), ("Higher in 6/9 pairs.", False)])
def test_ollama_and_openai_use_the_same_numeric_guard(monkeypatch, claim, accepted):
    evidence = [{"passage_id": "P1", "text": "Higher in five of nine pairs.",
                 "section": "results"}]
    payload = {"evidence": evidence, "summary_input": evidence[0]["text"], "selection_diagnostics": {}}
    monkeypatch.setattr(scientific, "build_summary_payload", lambda paper: copy.deepcopy(payload))
    raw = response(claim)
    # Exercise the default Ollama branch using its actual ChatText boundary.
    def ollama_summary(paper):
        return scientific.summarize_scientific(paper, chat=lambda *a, **k: ChatText(raw, "ollama-mock", {}))
    monkeypatch.setattr(providers, "summarize_scientific", ollama_summary)
    paper = {"title": "Numerical support", "url": "https://example.org/paper"}
    ollama = providers.summarize_scientific_record(paper, provider="ollama")
    # Restore the shared summarizer for the injected OpenAI adapter.
    monkeypatch.setattr(providers, "summarize_scientific", scientific.summarize_scientific)
    envelope = {"model": "gpt-5.4-mini", "status": "completed", "usage": None}
    mock_response = SimpleNamespace(output_text=raw, model_dump=lambda **kwargs: envelope)
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: mock_response))
    openai = providers.summarize_scientific_record(paper, provider="openai", client=client)
    assert ollama["scientific_sections"] == openai["scientific_sections"]
    assert ollama["generation_issues"] == openai["generation_issues"]
    assert openai["scientific_sections"]["quantitative_findings"]["text"] == (
        "Source passage (unverified): " + evidence[0]["text"])
    assert any(issue["reason"] == "unreferenced_or_new_number" for issue in openai["generation_issues"]) is not accepted

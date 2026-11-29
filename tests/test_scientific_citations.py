"""Citation identity/order tests; rendering never performs inference or retrieval."""
import copy
from html.parser import HTMLParser
import json
from pathlib import Path
import socket

import pytest

from web.digest import generate_digest_html
from web.scientific_citations import SECTION_TITLES


class ScientificHTML(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.sections = {}
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "section" and "data-summary-section" in attrs:
            self.current = attrs["data-summary-section"]
            self.sections[self.current] = {"ids": [], "statuses": [], "text": ""}
        if self.current and tag == "li" and "data-citation-status" in attrs:
            self.sections[self.current]["ids"].append(attrs.get("data-passage-id"))
            self.sections[self.current]["statuses"].append(attrs["data-citation-status"])

    def handle_endtag(self, tag):
        if tag == "section":
            self.current = None

    def handle_data(self, data):
        if self.current:
            self.sections[self.current]["text"] += data


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network prohibited")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def paper():
    return {
        "title": "Scientific citation fixture", "url": "https://example.org/paper", "topic": "Other",
        "summary_format": "scientific_sections", "generation_mode": "llm",
        "scientific_sections": {key: {"text": f"Stored {key} statement.", "passage_ids": [f"P{index}"]}
                                for index, key in enumerate(SECTION_TITLES)},
        "selected_evidence": [{"passage_id": f"P{index}", "text": f"Exact source {index}.",
                               "section_title": f"Source heading {index}", "source_type": "pdf",
                               "page_start": index + 1, "page_end": index + 1}
                              for index in range(6)],
        "tldr": "Stale display text must not replace validated scientific section content.",
        "provenance": [{"claim": "Candidate association", "support_status": "verified", "evidence": [
            {"passage_id": "UNRELATED", "section": "results", "text": "UNRELATED CANDIDATE SOURCE"}]}],
    }


def render(paper):
    return generate_digest_html([paper], "Offline fixture")


def test_six_sections_resolve_exact_ids_and_never_render_candidate_substitutes(paper):
    original = copy.deepcopy(paper)
    html = render(paper)
    parsed = ScientificHTML(html)
    assert list(parsed.sections) == list(SECTION_TITLES)
    for index, key in enumerate(SECTION_TITLES):
        section = parsed.sections[key]
        assert section["ids"] == [f"P{index}"]
        assert section["statuses"] == ["resolved"]
        assert f"Exact source {index}." in section["text"]
        assert f"Source heading {index}" in section["text"]
        assert f"Page {index + 1}" in section["text"]
        assert paper["scientific_sections"][key]["text"] in section["text"]
        assert all(f"Exact source {other}." not in section["text"] for other in range(6) if other != index)
    assert "Model-supplied citations" in html
    assert "Scientific support has not been independently verified" in html
    assert "UNRELATED CANDIDATE SOURCE" not in html
    assert "Stale display text" not in html
    assert "Candidate source passages" not in html
    assert paper == original


def test_multiple_citations_preserve_order_and_duplicates(paper):
    paper["scientific_sections"]["methodology"]["passage_ids"] = ["P4", "P0", "P4"]
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert section["ids"] == ["P4", "P0", "P4"]
    assert section["text"].index("Exact source 4.") < section["text"].index("Exact source 0.")
    assert section["text"].count("Exact source 4.") == 2


def test_missing_id_stays_visible_between_resolved_citations(paper):
    paper["scientific_sections"]["validation"]["passage_ids"] = ["P2", "MISSING", "P0"]
    section = ScientificHTML(render(paper)).sections["validation"]
    assert section["ids"] == ["P2", "MISSING", "P0"]
    assert section["statuses"] == ["resolved", "missing", "resolved"]
    assert "Citation unavailable" in section["text"]
    assert "Exact source 3." not in section["text"]


@pytest.mark.parametrize("invalid", [None, 3, True, [], {}, "", " "])
def test_invalid_id_does_not_crash_or_resolve_to_other_evidence(paper, invalid):
    paper["scientific_sections"]["methodology"]["passage_ids"] = [invalid]
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert section["statuses"] == ["invalid"]
    assert "invalid passage ID" in section["text"]
    assert "Exact source" not in section["text"]


@pytest.mark.parametrize("ids", [None, "P1", {"passage_id": "P1"}, 1])
def test_invalid_citation_list_is_reported(paper, ids):
    paper["scientific_sections"]["methodology"]["passage_ids"] = ids
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert section["ids"] == []
    assert "Citation list unavailable or invalid" in section["text"]
    assert "Exact source" not in section["text"]


def test_empty_citations_are_not_filled_from_candidates(paper):
    paper["scientific_sections"]["limitations"]["passage_ids"] = []
    section = ScientificHTML(render(paper)).sections["limitations"]
    assert section["ids"] == []
    assert "No passage IDs recorded" in section["text"]
    assert "Exact source" not in section["text"]


@pytest.mark.parametrize("packet", [None, {}, [], "unavailable"])
def test_missing_selected_packet_never_uses_full_pool_or_provenance(paper, packet):
    paper["passages"] = copy.deepcopy(paper["selected_evidence"])
    paper["selected_evidence"] = packet
    html = render(paper)
    for section in ScientificHTML(html).sections.values():
        assert section["statuses"] == ["missing"]
        assert "Exact source" not in section["text"]
    assert "UNRELATED CANDIDATE SOURCE" not in html


def test_duplicate_packet_ids_are_ambiguous_not_silently_chosen(paper):
    paper["selected_evidence"].append({"passage_id": "P1", "text": "Conflicting replacement"})
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert section["statuses"] == ["ambiguous"]
    assert "duplicate passage ID" in section["text"]
    assert "Conflicting replacement" not in section["text"]
    assert "Exact source 1." not in section["text"]


def test_missing_passage_text_is_unavailable(paper):
    paper["selected_evidence"][1].pop("text")
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert section["statuses"] == ["missing_text"]


@pytest.mark.parametrize("page", [None, 0, -1, True, "5", "<script>5</script>"])
def test_invalid_or_missing_pdf_pages_are_not_fabricated(paper, page):
    paper["selected_evidence"][1]["page_start"] = page
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert "Page unavailable" in section["text"]


def test_pdf_page_range_and_abstract_page_handling(paper):
    paper["selected_evidence"][1]["page_end"] = 4
    assert "Pages 2–4" in ScientificHTML(render(paper)).sections["methodology"]["text"]
    paper["selected_evidence"][1]["source_type"] = "abstract"
    section = ScientificHTML(render(paper)).sections["methodology"]
    assert "Abstract evidence; PDF page unavailable" in section["text"]
    assert "Pages 2" not in section["text"]


def test_passages_ids_and_metadata_are_escaped_as_data(paper):
    pid = 'P"><script>alert(1)</script>'
    paper["scientific_sections"]["methodology"]["passage_ids"] = [pid]
    paper["selected_evidence"][1].update(passage_id=pid, section_title="<img src=x onerror=evil()>",
                                        text="<script>evil()</script> & [link](javascript:evil)")
    html = render(paper)
    section = ScientificHTML(html).sections["methodology"]
    assert section["ids"] == [pid]
    assert "<script>" not in html and "<img " not in html
    assert "&lt;script&gt;evil()&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=evil()&gt;" in html
    assert '[link](javascript:evil)' in html  # Plain quoted source, never a link.
    assert 'href="javascript:' not in html


@pytest.mark.parametrize("mode,label", [("llm", "Model-supplied citations"),
                                      ("extractive_fallback", "Extractive fallback source references"),
                                      ("unknown", "Recorded section citations")])
def test_citation_origin_is_not_independent_verification(paper, mode, label):
    paper["generation_mode"] = mode
    paper["scientific_support_status"] = "verified"
    html = render(paper)
    assert label in html
    assert "Scientific support has not been independently verified" in html
    assert "Support status: Verified" not in html


@pytest.mark.parametrize("sections", [None, {}, {"methodology": {"text": "Old section", "passage_ids": ["P1"]}}])
def test_older_incomplete_scientific_summary_preserves_text_without_candidate_fallback(paper, sections):
    paper["scientific_sections"] = sections
    html = render(paper)
    assert paper["tldr"] in html
    assert "Section citations unavailable" in html
    assert "UNRELATED CANDIDATE SOURCE" not in html


def test_legacy_non_scientific_rendering_is_preserved(paper):
    paper.pop("summary_format")
    paper.pop("scientific_sections")
    html = render(paper)
    assert paper["tldr"] in html
    assert "Candidate source passages" in html
    assert "UNRELATED CANDIDATE SOURCE" in html
    assert "data-summary-section" not in html


def test_structured_older_record_without_format_marker_uses_actual_citations(paper):
    paper.pop("summary_format")
    assert ScientificHTML(render(paper)).sections["methodology"]["ids"] == ["P1"]


def test_partial_older_record_without_format_marker_does_not_use_candidates(paper):
    paper.pop("summary_format")
    paper["scientific_sections"] = {"methodology": {"text": "Old section", "passage_ids": ["MISSING"]}}
    html = render(paper)
    assert paper["tldr"] in html
    assert "Section citations unavailable" in html
    assert "UNRELATED CANDIDATE SOURCE" not in html


def test_section_display_contract_matches_scientific_contract():
    from summarization.scientific_summary import SECTIONS
    assert SECTION_TITLES == SECTIONS


def test_stage1_authored_fixture_has_compatible_citations_and_is_not_model_output():
    path = Path(__file__).parent / "fixtures/scientific/kolta-stage1-citation-summary.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["fixture_kind"] == "offline_authored_summary_not_model_output"
    from summarization.scientific_summary import validate_sections
    checked, issues = validate_sections(json.dumps(saved["scientific_sections"]), saved["selected_evidence"])
    assert issues == [] and checked == saved["scientific_sections"]
    parsed = ScientificHTML(render(saved))
    for key, entry in saved["scientific_sections"].items():
        assert parsed.sections[key]["ids"] == entry["passage_ids"]
        assert all(status == "resolved" for status in parsed.sections[key]["statuses"])

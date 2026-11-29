from web.evidence_visuals import render_evidence_coverage


def test_coverage_uses_only_unique_paper_bound_passages():
    url = "https://example.org/paper"
    def passage(pid, section, owner=url):
        return {"passage_id": pid, "section": section, "paper_id": owner, "text": "Recorded text"}
    packet = [passage("1", "methods"), passage("2", "results"),
              passage("3", "foreign", "https://example.org/other"),
              passage("4", "duplicate"), passage("4", "duplicate")]
    html = render_evidence_coverage({"url": url, "selected_evidence": packet})
    assert "2 unique" in html
    assert html.count("width:50.0000%") == 2
    assert "foreign" not in html and "duplicate" not in html
    assert "not the full article or evidence strength" in html


def test_no_visual_without_valid_evidence():
    assert render_evidence_coverage({"url": "https://example.org/paper"}) == ""
    assert render_evidence_coverage({"url": "https://example.org/paper", "selected_evidence": [{}]}) == ""

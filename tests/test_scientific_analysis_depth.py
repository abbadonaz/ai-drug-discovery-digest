from summarization.scientific_analysis import analysis_groups
from web.scientific_citations import render_analysis_appendix


def test_analysis_only_indexes_unique_same_paper_passages():
    url = "https://example.org/a"
    def passage(pid, section, text, owner=url):
        return {"passage_id": pid, "paper_id": owner, "section": section,
                "text": text, "source_type": "pdf", "page_start": 2}
    evidence = [
        passage("P1", "methods", "A method with <script>escaped markup</script>."),
        passage("P2", "training_validation", "A scaffold split was used."),
        passage("P3", "results", "RMSE was 1.2."),
        passage("P4", "results", "Foreign result.", "https://example.org/b"),
        passage("P5", "references", "Not evidence."),
        passage("P6", "limitations", "Duplicate A."),
        passage("P6", "limitations", "Duplicate B."),
    ]
    groups = analysis_groups(url, evidence)
    assert groups["Method and model architecture"] == ["P1"]
    assert groups["Dataset and validation"] == ["P2"]
    assert groups["Quantitative results"] == ["P3"]
    assert not groups["Limitations and discussion"]
    html = render_analysis_appendix({"url": url, "analysis_depth": "extended_v1", "selected_evidence": evidence})
    assert "RMSE was 1.2." in html
    assert "Foreign result" not in html and "Duplicate A" not in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "not present in the selected evidence" in html
    assert "not independently verified" in html
    assert render_analysis_appendix({"url": url, "selected_evidence": evidence}) == ""

import pytest
from web.research_library import load_library, merge_library, render_library
from evaluation.feedback import load_labels, record_label
from summarization.reading_guide import reading_questions


def test_library_history_and_escaping(tmp_path):
    initial = load_library(tmp_path / "library.json")
    paper = {"title": "<script>alert(1)</script>", "url": "https://example.org/a",
             "doi": "10.1234/a", "interest_tags": ["DEL & screening informatics"]}
    first = merge_library(initial, [paper], "2026-11-01")
    second = merge_library(first, [{**paper, "url": "https://example.org/b", "brief": True}], "2026-11-08")
    assert len(second["papers"]) == 1
    record = next(iter(second["papers"].values()))
    assert record["issues"] == ["2026-11-01", "2026-11-08"]
    assert record["featured"]
    page = render_library(second)
    assert "posts/2026-11-01.html" in page
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page
    assert initial["papers"] == {}


def test_library_fails_closed(tmp_path):
    path = tmp_path / "library.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        load_library(path)
    with pytest.raises(ValueError):
        merge_library({"papers": {}}, [{"title": "x", "url": "javascript:alert(1)"}], "2026-11-01")


def test_feedback_and_reading_questions(tmp_path):
    path = tmp_path / "feedback.json"
    record_label(path, "https://example.org/a", 3)
    record_label(path, "https://example.org/a", 2)
    assert load_labels(path) == {"https://example.org/a": 2}
    with pytest.raises(ValueError):
        record_label(path, "https://example.org/a", 4)
    assert "replicate" in reading_questions(["DEL & screening informatics"])[0]
    assert reading_questions(["unknown"]) == []

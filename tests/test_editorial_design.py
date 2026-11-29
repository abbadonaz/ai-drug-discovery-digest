from web.blog_template import render_blog
from web.research_library import render_library


def test_masthead_nested_navigation_and_skip_link():
    html = render_blog("<p>Content</p>", root_prefix="../", library_enabled=True)
    assert 'href="../index.html"' in html
    assert 'href="../archive.html"' in html
    assert 'href="../library.html"' in html
    assert 'href="#main-content"' in html
    assert 'id="main-content"' in html
    assert "prefers-reduced-motion" in html


def test_library_filters_escape_untrusted_metadata():
    library = {"schema": 1, "papers": {"a": {"title": "Paper", "url": "https://example.org/paper",
        "tags": ['<script>alert(1)</script>'], "issues": ["2026-11-29"], "featured": True}}}
    html = render_library(library)
    assert 'id="library-topic"' in html
    assert 'id="library-issue"' in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>alert(1)</script>" not in html
    assert 'data-issues=' in html

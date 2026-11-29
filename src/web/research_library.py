"""Index published papers without inventing bibliographic metadata."""
from datetime import date
from html import escape
import json
from pathlib import Path
from urllib.parse import urlsplit

from pipeline.deduplication import normalize_doi
from web.blog_template import render_blog
from triage.taxonomy import TOPIC_KEYWORDS

PUBLIC_TOPICS = set(TOPIC_KEYWORDS) | {"Other"}


def safe_url(value):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def valid_issue(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def load_library(path):
    path = Path(path)
    if not path.exists():
        return {"schema": 1, "papers": {}}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("papers"), dict):
        raise ValueError("Invalid research library; refusing to discard history")
    for item in raw["papers"].values():
        if not isinstance(item, dict) or not safe_url(item.get("url")) or not isinstance(item.get("title"), str):
            raise ValueError("Invalid library record")
        if not isinstance(item.get("issues"), list) or not item["issues"] or not all(valid_issue(i) for i in item["issues"]):
            raise ValueError("Invalid issue history")
        if not isinstance(item.get("tags"), list) or not all(isinstance(t, str) for t in item["tags"]):
            raise ValueError("Invalid research tags")
    return raw


def merge_library(previous, summaries, issue):
    if not valid_issue(issue):
        raise ValueError("Expected ISO issue date")
    records = {key: {**item, "tags": [tag for tag in item["tags"] if tag in PUBLIC_TOPICS] or ["Other"]}
               for key, item in previous["papers"].items()}
    for paper in summaries:
        url = paper.get("url")
        if not safe_url(url):
            raise ValueError("Invalid library source URL")
        doi = normalize_doi(paper.get("doi_identity")) or normalize_doi(paper.get("doi"))
        key = "doi:" + doi if doi else "url:" + url
        old = records.get(key, {})
        aliases = records.pop("url:" + url, {}) if doi else {}
        records[key] = {
            "title": str(paper["title"]), "url": url, "doi": doi,
            "tags": sorted(set(old.get("tags", [])) | set(aliases.get("tags", [])) | {paper.get("topic") if paper.get("topic") in PUBLIC_TOPICS else "Other"}),
            "issues": sorted(set(old.get("issues", [])) | set(aliases.get("issues", [])) | {issue}),
            "featured": bool(old.get("featured") or aliases.get("featured") or not paper.get("brief")),
        }
    return {"schema": 1, "papers": records}


def render_library(library):
    rows = []
    papers = sorted(library["papers"].values(), key=lambda p: (p["issues"][-1], p["title"]), reverse=True)
    topics = sorted({tag for paper in papers for tag in paper["tags"]})
    dates = sorted({issue for paper in papers for issue in paper["issues"]}, reverse=True)
    for paper in papers:
        issues = " · ".join(f'<a href="posts/{escape(issue)}.html">{escape(issue)}</a>' for issue in paper["issues"])
        tags = escape(" · ".join(paper["tags"]))
        kind = "Featured at least once" if paper["featured"] else "Reference"
        rows.append(f'<article class="library-entry" data-topics="{escape(json.dumps(paper["tags"]), quote=True)}" data-issues="{escape(json.dumps(paper["issues"]), quote=True)}"><h3><a href="{escape(paper["url"], quote=True)}">{escape(paper["title"])}</a></h3>'
                    f'<p>{tags}</p><p class="summary-modes">{kind} · Issues: {issues}</p></article>')
    content = '<h2>Research library</h2><p>Published references indexed by topic and issue. Coverage starts with the first library-enabled publication.</p>'
    topic_options = "".join(f'<option value="{escape(t, quote=True)}">{escape(t)}</option>' for t in topics)
    date_options = "".join(f'<option value="{escape(d, quote=True)}">{escape(d)}</option>' for d in dates)
    content += ('<div class="library-filters"><div><label for="library-query">Search titles and topics</label>'
                '<input id="library-query" type="search"></div>'
                '<div><label for="library-topic">Research topic</label><select id="library-topic"><option value="">All topics</option>'
                + topic_options + '</select></div><div><label for="library-issue">Issue date</label>'
                '<select id="library-issue"><option value="">All issues</option>' + date_options + '</select></div></div>')
    content += '<p id="library-count" aria-live="polite"></p><div>' + "".join(rows) + '</div>'
    content += """<script>
(function () {
  const input = document.getElementById('library-query');
  const topic = document.getElementById('library-topic');
  const issue = document.getElementById('library-issue');
  const entries = Array.from(document.querySelectorAll('.library-entry'));
  const count = document.getElementById('library-count');
  function filter() {
    const query = input.value.trim().toLowerCase();
    let shown = 0;
    for (const entry of entries) {
      const topics = JSON.parse(entry.dataset.topics);
      const issues = JSON.parse(entry.dataset.issues);
      entry.hidden = !(entry.textContent.toLowerCase().includes(query) &&
        (!topic.value || topics.includes(topic.value)) && (!issue.value || issues.includes(issue.value)));
      if (!entry.hidden) shown++;
    }
    count.textContent = shown + ' of ' + entries.length + ' references';
  }
  input.addEventListener('input', filter);
  topic.addEventListener('change', filter);
  issue.addEventListener('change', filter);
  filter();
})();
</script>"""
    return render_blog(content, page_title="Molecular Intelligence | Research library",
                       page_tagline="A cumulative index of computational drug discovery literature", library_enabled=True)

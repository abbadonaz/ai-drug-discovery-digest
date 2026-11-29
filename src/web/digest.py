from web.scientific_citations import render_compact_scientific_summary
from web.evidence_visuals import render_evidence_coverage
from collections import defaultdict
from collections.abc import Iterable
from html import escape
import re

import markdown

from web.markdown_safety import SafeURLExtension
from web.scientific_citations import render_scientific_summary, render_analysis_appendix
from summarization.reading_guide import reading_questions
from triage.taxonomy import TOPIC_KEYWORDS


def clean_llm_output(text):
    if not text:
        return ""

    text = text.replace("\r\n", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"\s*\[E\d+\]", "", text)
    text = re.sub(r"\bThe paper\s+\"([^\"]+)\"\s+", "", text)
    text = re.sub(r"\bThis paper\s+\"([^\"]+)\"\s+", "", text)

    headings = [
        "Problem",
        "Method",
        "Dataset / Benchmark",
        "Key Findings",
        "Why It Matters",
    ]
    for heading in headings:
        text = re.sub(
            rf"(?:^|\n)\s*#+\s*{re.escape(heading)}\s*",
            f"\n\n### {heading}\n",
            text,
            flags=re.IGNORECASE,
        )

    return text.strip()


def render_markdown(text):
    cleaned = clean_llm_output(text)
    if not cleaned:
        return "<p>No summary available.</p>"
    return markdown.markdown(
        escape(cleaned), extensions=["extra", "sane_lists", SafeURLExtension()]
    )


def slugify_title(title):
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return slug or "paper"


def featured_anchors(titles: Iterable[str]) -> list[str]:
    occurrences: dict[str, int] = defaultdict(int)
    anchors = []
    for title in titles:
        slug = slugify_title(title)
        occurrences[slug] += 1
        count = occurrences[slug]
        # The double hyphen separates generated suffixes from ordinary title slugs.
        if count > 1 or re.fullmatch(r"topic-(?:tab|panel)-[0-9]+", slug):
            slug = f"{slug}--{count}"
        anchors.append(slug)
    return anchors


def _render_topic_badges(summary_count, brief_count):
    return f"""
    <div class="digest-stats">
        <div class="stat-card">
            <span class="stat-value">{summary_count}</span>
            <span class="stat-label">Featured papers</span>
        </div>
        <div class="stat-card">
            <span class="stat-value">{brief_count}</span>
            <span class="stat-label">Additional references</span>
        </div>
    </div>
    """


def _score_label(value):
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def _cluster_name(paper):
    return paper.get("cluster_label") or paper.get("topic", "Other")


def _paper_metric(paper, key):
    return escape(_score_label(paper.get(key)))


def _render_research_brief(featured, brief):
    if not featured and not brief:
        return ""

    topics = defaultdict(int)
    clusters = defaultdict(int)
    for paper in featured + brief:
        topics[paper.get("topic", "Other")] += 1
        clusters[_cluster_name(paper)] += 1

    top_topics = sorted(topics.items(), key=lambda item: item[1], reverse=True)[:4]
    top_clusters = sorted(clusters.items(), key=lambda item: item[1], reverse=True)[:4]

    topic_items = "".join(
        f"<li><strong>{escape(topic)}</strong><span>{count} paper(s)</span></li>"
        for topic, count in top_topics
    )
    cluster_items = "".join(
        f"<li><strong>{escape(cluster)}</strong><span>{count} representative/reference paper(s)</span></li>"
        for cluster, count in top_clusters
    )

    return f"""
    <section class="briefing-panel">
        <div>
            <h2 class="section-headline">Research brief</h2>
            <p class="section-subtitle">A compact orientation layer for scanning the week before opening individual papers.</p>
        </div>
        <div class="briefing-grid">
            <div class="briefing-block">
                <h3>Dominant topics</h3>
                <ul class="signal-list">{topic_items}</ul>
            </div>
            <div class="briefing-block">
                <h3>Active clusters</h3>
                <ul class="signal-list">{cluster_items}</ul>
            </div>
        </div>
    </section>
    """


def _render_cluster_map(featured):
    clusters = defaultdict(list)
    for paper in featured:
        cluster_label = paper.get("cluster_label")
        if cluster_label:
            clusters[cluster_label].append(paper)

    if not clusters:
        return ""

    html = """
    <section class="comparison-section">
        <h2 class="section-headline">Weekly literature map</h2>
        <p class="section-subtitle">Cluster context for the featured selection; ranking may also incorporate research interests.</p>
        <div class="cluster-grid">
    """

    for label, papers in sorted(clusters.items()):
        overview = papers[0].get("cluster_overview") or f"{label} includes {len(papers)} selected representative paper(s)."
        html += f"""
        <div class="cluster-row">
            <div>
                <h3>{escape(label)}</h3>
                <p>{escape(overview)}</p>
            </div>
            <span>{len(papers)} selected</span>
        </div>
        """

    html += """
        </div>
    </section>
    """
    return html


def _render_comparison_table(featured, anchors):
    if not featured:
        return ""

    rows = ""
    for index, (paper, anchor) in enumerate(zip(featured, anchors, strict=True), start=1):
        rows += f"""
        <tr>
            <td>{index}</td>
            <td><a href="#{anchor}">{escape(paper['title'])}</a></td>
            <td>{escape(paper.get('topic', 'Other'))}</td>
            <td>{escape(_cluster_name(paper))}</td>
            <td>{_paper_metric(paper, 'score')}</td>
        </tr>
        """

    return f"""
    <section class="comparison-section">
        <h2 class="section-headline">At-a-glance comparison</h2>
        <p class="section-subtitle">Compare topic fit and ranking order. Scores are selection preferences, not scientific quality measures.</p>
        <div class="table-wrap">
            <table class="comparison-table">
                <thead>
                    <tr>
                        <th>Rank</th>
                        <th>Paper</th>
                        <th>Topic</th>
                        <th>Cluster</th>
                        <th>Digest score</th>
                    </tr>
                </thead>
                <tbody>{rows}</tbody>
            </table>
        </div>
    </section>
    """


def _render_provenance(paper):
    # No verification contract exists: even an imported status cannot establish
    # support. Missing legacy status and arbitrary status strings stay unverified.
    provenance = paper.get("provenance") or []
    if not provenance:
        return ""

    items = ""
    for claim in provenance[:2]:
        evidence = claim.get("evidence") or []
        evidence_lines = "".join(
            f"<li><span>{escape(item.get('section', 'evidence'))}</span>{escape(item.get('text', ''))}</li>"
            for item in evidence[:2]
            if item.get("text")
        )
        if not evidence_lines:
            continue
        items += f"""
        <details class="evidence-detail">
            <summary>{escape(claim.get("claim", "Evidence"))}</summary>
            <p>Support status: Unverified</p>
            <ul>{evidence_lines}</ul>
        </details>
        """

    if not items:
        return ""

    return f"""
    <div class="evidence-box">
        <h5>Candidate source passages</h5>
        <p>Passages are associated by position and role. Factual support has not been verified.</p>
        {items}
    </div>
    """


def _render_summary_modes(paper):
    generation = {
        "llm": "LLM-generated",
        "extractive_fallback": "Extractive fallback",
        "unavailable": "Unavailable (failure notice)",
        "not_generated": "Not generated (reference only)",
    }.get(paper.get("generation_mode"), "Unknown")
    evidence = {
        "pdf_full_text": "PDF/full text available (selected passages may be abstract-only)",
        "abstract_only": "Abstract only",
    }.get(paper.get("evidence_mode"), "Unknown")
    used = paper.get("summary_evidence_mode")
    detail = ""
    if used:
        detail = " Referenced evidence (unverified): " + {"pdf_full_text": "full-text passages", "abstract_only": "abstract only; not a comprehensive article review", "unknown": "not established"}.get(used, "unknown") + "."
        detail += " Model: " + escape(str(paper.get("model_identity") or "not used / unknown")) + "."
        if paper.get("withheld_sections"):
            detail += f" Sections withheld by mechanical checks: {len(paper['withheld_sections'])}. Source support remains unverified."
        if paper.get("full_text_fallback_reason"):
            detail += " Full-text fallback: " + escape(str(paper["full_text_fallback_reason"])) + "."
    return f'<p class="summary-modes">Summary generation: {generation}. Evidence available: {evidence}.{detail}</p>'


def _render_topic_card(paper, rank, anchor):
    compact = paper.get("ranking_version", 0) >= 4 and paper.get("summary_format") == "scientific_sections"
    scientific_html = render_compact_scientific_summary(paper) if compact else render_scientific_summary(paper, render_markdown)
    summary_html = scientific_html if scientific_html is not None else render_markdown(paper.get("tldr", ""))
    provenance_html = "" if scientific_html is not None else _render_provenance(paper)
    tags = paper.get('topic') if paper.get('topic') in TOPIC_KEYWORDS else 'Other'
    interest_html = f'<p class="interest-tags">Research category: {escape(tags)}</p>' if tags else ''
    questions = reading_questions([tags])
    if not questions:
        questions = ['Assess whether the method can generalize across datasets and chemical series. Distinguish demonstrated transfer from proposed integration.']
    guide = ('<aside class="reading-guide"><h5>Questions for critical reading</h5><p>Editorial prompts, not findings of this paper.</p><ul>' + ''.join(f'<li>{escape(q)}</li>' for q in questions) + '</ul></aside>') if questions else ''
    return f"""
    <article class="paper-card-featured" id="{anchor}">
        <div class="paper-rank">#{rank}</div>
        <h4 class="paper-title-featured">{escape(paper['title'])}</h4>
        <div class="paper-meta-line">{escape(tags)}</div>
        <div class="paper-summary-featured">
            {interest_html if not compact else ""}
            {_render_summary_modes(paper) if not compact else ""}
            {summary_html}
        </div>
        {provenance_html}
        {render_evidence_coverage(paper) if not compact else ""}
        {render_analysis_appendix(paper) if not compact else ""}
        {guide}
        <div class="paper-footer">
            <a href="{escape(paper['url'])}" class="link-read-more">Read paper</a>
        </div>
    </article>
    """


def _render_reference_list(papers):
    if not papers:
        return "<p class=\"section-subtitle\">No lightweight references for this topic.</p>"

    links = ""
    for paper in papers:
        links += f"""
        <div class="brief-item">
            <a href="{escape(paper['url'])}" class="brief-link">{escape(paper['title'])}</a>
            {_render_summary_modes(paper)}
        </div>
        """

    return f"<div class=\"brief-list compact-reference-list\">{links}</div>"


def _render_topic_tabs(featured, brief, anchors):
    topic_names = sorted({
        paper.get("topic", "Other")
        for paper in featured + brief
    })
    if not topic_names:
        return ""

    ranked_featured = list(enumerate(zip(featured, anchors, strict=True), start=1))

    controls = ""
    panels = ""
    group_id = "topic-tabs"

    for index, topic in enumerate(topic_names):
        tab_id = f"topic-tab-{index}"
        panel_id = f"topic-panel-{index}"
        topic_featured = [
            (rank, paper, anchor) for rank, (paper, anchor) in ranked_featured
            if paper.get("topic", "Other") == topic
        ]
        topic_brief = [paper for paper in brief if paper.get("topic", "Other") == topic]
        checked = " checked" if index == 0 else ""

        controls += f"""
        <input class="topic-tab-input" type="radio" name="{group_id}" id="{tab_id}" aria-controls="{panel_id}"{checked}>
        <label class="topic-tab-label" for="{tab_id}">
            <span>{escape(topic)}</span>
            <strong>{len(topic_featured)} + {len(topic_brief)}</strong>
        </label>
        """

        featured_cards = "".join(
            _render_topic_card(paper, rank, anchor)
            for rank, paper, anchor in topic_featured
        )

        panels += f"""
        <section class="topic-tab-panel" id="{panel_id}">
            <div class="topic-panel-header">
                <div>
                    <h3>{escape(topic)}</h3>
                    <p>{len(topic_featured)} featured summary paper(s), {len(topic_brief)} additional reference(s).</p>
                </div>
                <span>{len(topic_featured) + len(topic_brief)} total</span>
            </div>
            <div class="topic-panel-grid">
                <div>
                    <h4>Featured analysis</h4>
                    <div class="papers-grid">
                        {featured_cards or '<p class="section-subtitle">No expanded summaries for this topic.</p>'}
                    </div>
                </div>
                <aside class="topic-reference-panel">
                    <h4>Additional references</h4>
                    {_render_reference_list(topic_brief)}
                </aside>
            </div>
        </section>
        """

    return f"""
    <section class="topic-tabs-section">
        <div class="topic-tabs-header">
            <h2 class="section-headline">Explore by research category</h2>
            <p class="section-subtitle">Switch categories to compare expanded summaries, cluster context, and additional references without losing the weekly overview.</p>
        </div>
        <div class="topic-tabs">
            <style>{''.join(f'.topic-tab-controls:has(#topic-tab-{i}:checked) ~ .topic-tab-panels #topic-panel-{i} {{ display:block; }}' for i in range(len(topic_names)))}</style>
            <div class="topic-tab-controls">{controls}</div>
            <div class="topic-tab-panels">{panels}</div>
        </div>
    </section>
    """


def generate_digest_html(summaries, narrative):
    featured = [paper for paper in summaries if not paper.get("brief", False)]
    brief = [paper for paper in summaries if paper.get("brief", False)]
    anchors = featured_anchors(paper["title"] for paper in featured)

    if any(p.get("ranking_version", 0) >= 4 for p in featured):
        return _render_compact_issue(featured, brief, anchors)
    html = _render_topic_badges(len(featured), len(brief))
    html += _render_research_brief(featured, brief)
    html += _render_cluster_map(featured)
    html += _render_comparison_table(featured, anchors)

    html += f"""
    <section class="insights-container">
        <h2 class="section-headline">Weekly research themes</h2>
        <p class="section-subtitle">Editorial orientation to the selected literature; consult recorded source passages for scientific claims.</p>
        <div class="insights-body">
            {render_markdown(narrative)}
        </div>
    </section>
    """

    html += _render_topic_tabs(featured, brief, anchors)

    return html


def _render_compact_issue(featured, brief, anchors):
    contents = "".join(f'<li><a href="#{anchor}">{escape(paper["title"])}</a></li>'
                       for paper, anchor in zip(featured, anchors, strict=True))
    cards = "".join(_render_topic_card(paper, rank, anchor)
                    for rank, (paper, anchor) in enumerate(zip(featured, anchors, strict=True), 1))
    groups = defaultdict(list)
    for paper in brief:
        groups[paper.get("topic") or "Other"].append(paper)
    radar = "".join(f'<section class="radar-group"><h3>{escape(topic)}</h3><ul>' +
                    "".join(f'<li><a href="{escape(p["url"], quote=True)}">{escape(p["title"])}</a></li>' for p in papers) +
                    '</ul></section>' for topic, papers in sorted(groups.items()))
    return (f'<section class="issue-contents"><h2 class="section-headline">In this issue</h2>'
            f'<p class="editorial-meta">{len(featured)} research spotlights · {len(brief)} additional references</p><ol>{contents}</ol></section>'
            '<section class="issue-reading"><h2 class="section-headline">Research spotlights</h2>' + cards +
            '</section><section class="literature-radar"><h2 class="section-headline">Literature radar</h2>'
            '<div class="radar-grid">' + radar + '</div></section>')

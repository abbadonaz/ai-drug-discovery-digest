"""Render recorded scientific citations, without asserting scientific support.

Only the saved selected evidence is authoritative for resolving a section ID.
Candidate provenance and the current evidence selector are never consulted.
"""
from collections import defaultdict
from collections.abc import Callable
from html import escape
from summarization.scientific_analysis import analysis_groups


# Display labels for the existing six-section JSON contract. Kept here so the
# renderer does not import the inference/evidence-selection dependency graph.
SECTION_TITLES = {
    "research_question": "Research question", "methodology": "Methodology",
    "quantitative_findings": "Key quantitative findings", "validation": "Validation and reliability",
    "limitations": "Limitations", "relevance": "Relevance to computational drug discovery",
}


def _page_label(passage: dict) -> str:
    if passage.get("source_type") == "abstract":
        return "Abstract evidence; PDF page unavailable"
    start, end = passage.get("page_start"), passage.get("page_end")
    if type(start) is not int or start < 1:
        return "Page unavailable"
    if type(end) is int and end > start:
        return f"Pages {start}–{end}"
    return f"Page {start}"


def _evidence_index(paper: dict) -> dict[str, list[dict]]:
    indexed: dict[str, list[dict]] = defaultdict(list)
    evidence = paper.get("selected_evidence")
    if isinstance(evidence, list):
        for passage in evidence:
            if isinstance(passage, dict):
                pid = passage.get("passage_id")
                if isinstance(pid, str) and pid.strip():
                    indexed[pid].append(passage)
    return indexed


def _citation_items(ids: object, indexed: dict[str, list[dict]]) -> str:
    if not isinstance(ids, list):
        return '<p class="citation-unavailable">Citation list unavailable or invalid.</p>'
    if not ids:
        return "<p>No passage IDs recorded for this section.</p>"
    items = []
    for pid in ids:
        if not isinstance(pid, str) or not pid.strip():
            items.append('<li data-citation-status="invalid">Citation unavailable: invalid passage ID.</li>')
            continue
        matches = indexed.get(pid, [])
        label = f"<code>{escape(pid)}</code>"
        attrs = f'data-passage-id="{escape(pid, quote=True)}"'
        if not matches:
            content = f"{label} — Citation unavailable: passage not found in the saved evidence packet."
            status = "missing"
        elif len(matches) != 1:
            content = f"{label} — Citation unavailable: duplicate passage ID in the saved evidence packet."
            status = "ambiguous"
        elif not isinstance(matches[0].get("text"), str) or not matches[0]["text"].strip():
            content = f"{label} — Citation unavailable: source passage text is missing."
            status = "missing_text"
        else:
            passage = matches[0]
            title = passage.get("section_title") or passage.get("section") or "Source section unavailable"
            content = (f"{label} — {escape(str(title))} — {escape(_page_label(passage))}"
                       f"<blockquote><p>{escape(passage['text'])}</p></blockquote>")
            status = "resolved"
        items.append(f'<li {attrs} data-citation-status="{status}">{content}</li>')
    return "<ol>" + "".join(items) + "</ol>"


def render_scientific_summary(paper: dict, render_text: Callable[[str], str]) -> str | None:
    """Return scientific HTML, or None to retain the non-scientific renderer.

Older scientific records without a complete structured summary retain their
stored tldr and an explicit unavailable indicator, never candidate substitutes.
"""
    sections = paper.get("scientific_sections")
    complete = isinstance(sections, dict) and all(
        isinstance(sections.get(key), dict) and isinstance(sections[key].get("text"), str)
        for key in SECTION_TITLES)
    structured = isinstance(sections, dict) and any(
        isinstance(sections.get(key), dict) and (
            "text" in sections[key] or "passage_ids" in sections[key]) for key in SECTION_TITLES)
    if not complete:
        if paper.get("summary_format") != "scientific_sections" and not structured:
            return None
        return (render_text(paper.get("tldr", "")) +
                '<p class="citation-unavailable">Section citations unavailable: '
                'this summary has no complete structured section citations.</p>')

    indexed = _evidence_index(paper)
    source = {"llm": "Model-supplied citations.",
              "extractive_fallback": "Extractive fallback source references."}.get(
                  paper.get("generation_mode"), "Recorded section citations.")
    parts = [f"<p>{source} Scientific support has not been independently verified.</p>"]
    for key, title in SECTION_TITLES.items():
        entry = sections[key]
        ids = entry.get("passage_ids")
        count = f" ({len(ids)})" if isinstance(ids, list) else ""
        parts.append(
            f'<section class="scientific-summary-section" data-summary-section="{key}">'
            f"<h3>{title}</h3>{render_text(entry['text'])}"
            '<details class="evidence-detail">'
            f"<summary>Cited source passages{count}</summary>"
            '<p>Source association only; scientific support remains unverified.</p>'
            f"{_citation_items(ids, indexed)}</details></section>")
    return "".join(parts)


def render_analysis_appendix(paper: dict) -> str:
    if paper.get("analysis_depth") != "extended_v1":
        return ""
    indexed = _evidence_index(paper)
    groups = analysis_groups(paper.get("url"), paper.get("selected_evidence"))
    if not groups:
        return ""
    parts = ['<aside class="scientific-analysis"><h3>Extended source reading</h3>'
             '<p>Grouped by recorded source section; not independently verified. '
             'A missing passage is not evidence that the paper omitted the topic.</p>']
    for label, ids in groups.items():
        content = _citation_items(ids, indexed) if ids else '<p>Not detected / not present in the selected evidence.</p>'
        parts.append(f'<details class="evidence-detail"><summary>{escape(label)} ({len(ids)})</summary>{content}</details>')
    return "".join(parts) + "</aside>"


def render_compact_scientific_summary(paper: dict) -> str:
    """Render source-bound text once, preserve explicit citation mappings.

    Only exact saved passage text is rendered. Unknown or foreign IDs are
    reported, and no new claims or inferred evidence are introduced.
    """
    indexed = _evidence_index(paper)
    sections = paper.get("scientific_sections")
    if not isinstance(sections, dict):
        return '<p class="citation-unavailable">Structured evidence unavailable. Consult the original publication.</p>'
    seen = set()
    citations = []
    gaps = []
    mappings = []
    groups = []
    for key, title in SECTION_TITLES.items():
        entry = sections.get(key)
        ids = entry.get("passage_ids") if isinstance(entry, dict) else None
        if not isinstance(ids, list) or not ids:
            gaps.append(title)
            continue
        fresh = []
        valid = []
        for pid in ids:
            if not isinstance(pid, str) or not pid.strip():
                continue
            matches = indexed.get(pid, [])
            if len(matches) != 1 or matches[0].get("paper_id") != paper.get("url") or not isinstance(matches[0].get("text"), str) or not matches[0]["text"].strip():
                continue
            valid.append(pid)
            if pid not in seen:
                seen.add(pid)
                citations.append(pid)
                fresh.append(matches[0])
        if len(valid) != len(ids):
            gaps.append(title + " (citation unavailable)")
        if valid:
            mappings.append(f'<li>{escape(title)}: {escape(", ".join(valid))}</li>')
        if fresh:
            groups.append((key, title, fresh))
    full_sections = {indexed[pid][0].get("section") for pid in citations
                     if indexed[pid][0].get("source_type") == "pdf"}
    expanded = bool(full_sections & {"methods", "model_architecture", "experimental_setup", "training_validation", "datasets"}) and bool(full_sections & {"results", "results_discussion"})
    parts = ['<p class="evidence-status">' + ('Selected full-text methods and results' if expanded else 'Limited-evidence research note') +
             ' · Source passages, not independently verified scientific claims.</p>']
    if not expanded:
        parts.append('<p class="editorial-meta">The selected evidence does not support a comprehensive methodological review.</p>')
    for key, title, passages in groups:
        parts.append(f'<section class="scientific-summary-section" data-summary-section="{key}"><h3>{escape(title)}</h3>')
        for passage in passages:
            parts.append(f'<blockquote><p>{escape(passage["text"])}</p></blockquote>')
        parts.append('</section>')
    if gaps:
        parts.append('<p class="evidence-gap">Not established in selected evidence: ' + escape("; ".join(dict.fromkeys(gaps))) + '.</p>')
    if citations:
        # Text is already displayed above. The evidence index records identifiers
        # and source locations, rather than quoting the same passages again.
        items = []
        for pid in citations:
            passage = indexed[pid][0]
            items.append(f'<li data-passage-id="{escape(pid, quote=True)}" data-citation-status="resolved"><code>{escape(pid)}</code> — {escape(str(passage.get("section_title") or passage.get("section") or "Source section unavailable"))} — {escape(_page_label(passage))}</li>')
        parts.append('<details class="evidence-detail"><summary>Source evidence and section references</summary><p>Recorded source associations; scientific support remains unverified.</p><ol>' + "".join(items) + '</ol><ul>' + "".join(mappings) + '</ul></details>')
    return "".join(parts)

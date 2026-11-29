"""Original digest graphics derived only from saved evidence metadata.

No publisher images, figure reconstruction, or inferred numerical outcomes.
"""
from html import escape
from collections import Counter


def render_evidence_coverage(paper):
    """Show recorded passage counts, not evidence quality or article completeness."""
    packet = paper.get("selected_evidence")
    if not isinstance(packet, list) or not packet or not isinstance(paper.get("url"), str):
        return ""
    ids = Counter(p.get("passage_id") for p in packet
                  if isinstance(p, dict) and isinstance(p.get("passage_id"), str))
    counts = Counter()
    for passage in packet:
        if not isinstance(passage, dict):
            continue
        pid = passage.get("passage_id")
        if (not isinstance(pid, str) or not pid.strip() or ids[pid] != 1
                or passage.get("paper_id") != paper["url"]
                or not isinstance(passage.get("text"), str) or not passage["text"].strip()):
            continue
        section = passage.get("section")
        if isinstance(section, str) and section.strip():
            counts[section] += 1
    if not counts:
        return ""
    total = sum(counts.values())
    rows = []
    for section, count in sorted(counts.items()):
        label = escape(section.replace("_", " ").capitalize())
        rows.append(f'<li><span>{label}</span><span class="coverage-track" aria-hidden="true">'
                    f'<span class="coverage-fill" style="width:{100*count/total:.4f}%"></span></span>'
                    f'<span>{count}</span></li>')
    return ('<figure class="evidence-coverage"><figcaption>Recorded evidence coverage</figcaption>'
            f'<p>{total} unique, paper-bound passages with recorded section labels. '
            'Bars show shares of this selected packet, not the full article or evidence strength.</p>'
            '<ul>' + "".join(rows) + '</ul></figure>')

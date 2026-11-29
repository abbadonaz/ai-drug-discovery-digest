"""Build a deeper reading index over recorded evidence, not new scientific claims."""
from collections import Counter

ANALYSIS_GROUPS = {
    "Study objective": {"abstract", "introduction"},
    "Method and model architecture": {"methods", "model_architecture", "experimental_setup"},
    "Dataset and validation": {"datasets", "training_validation"},
    "Quantitative results": {"results", "results_discussion"},
    "Limitations and discussion": {"limitations", "discussion"},
    "Author conclusions": {"conclusion"},
}


def analysis_groups(paper_url, evidence):
    """Use only unique, paper-bound, saved source passages; classify by source heading."""
    if not isinstance(evidence, list):
        return {}
    counts = Counter(p.get("passage_id") for p in evidence
                     if isinstance(p, dict) and isinstance(p.get("passage_id"), str))
    groups = {label: [] for label in ANALYSIS_GROUPS}
    for passage in evidence:
        if not isinstance(passage, dict):
            continue
        pid = passage.get("passage_id")
        if (not isinstance(pid, str) or not pid.strip() or counts[pid] != 1
                or passage.get("paper_id") != paper_url
                or not isinstance(passage.get("text"), str) or not passage["text"].strip()):
            continue
        for label, sections in ANALYSIS_GROUPS.items():
            if passage.get("section") in sections:
                groups[label].append(pid)
                break
    return groups

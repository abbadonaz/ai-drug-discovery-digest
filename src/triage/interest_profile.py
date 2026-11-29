"""Personal relevance is a retrieval preference, not scientific quality."""
from dataclasses import dataclass
from pathlib import Path
import json
import math
import re

from triage.embeddings import encode_texts, cosine_similarity

DEFAULT_PROFILE = Path("config/research_interests.json")
PROFILE_FIELDS = ("interest_scores", "interest_tags", "interest_group", "personal_relevance", "interest_profile_version")


@dataclass(frozen=True)
class Interest:
    group: str
    name: str
    weight: float
    terms: tuple[str, ...]


@dataclass(frozen=True)
class Profile:
    version: int
    allocation: dict[str, float]
    diversity_penalty: float
    topics: tuple[Interest, ...]


def load_profile(path=DEFAULT_PROFILE):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    allocation = {k: float(v) for k, v in raw["allocation"].items()}
    topics = tuple(Interest(t["group"], t["name"], float(t["weight"]), tuple(t["terms"])) for t in raw["topics"])
    penalty = float(raw["diversity_penalty"])
    if not allocation or any(not math.isfinite(v) or v < 0 for v in allocation.values()) or not math.isclose(sum(allocation.values()), 1):
        raise ValueError("Interest allocations must be nonnegative and sum to one")
    if not 0 <= penalty <= 1 or not topics or len({t.name for t in topics}) != len(topics):
        raise ValueError("Invalid interest profile")
    if any(t.group not in allocation or not 0 < t.weight <= 1 or not t.name or not t.terms or any(not isinstance(term, str) or not term.strip() for term in t.terms) for t in topics):
        raise ValueError("Invalid interest topic")
    return Profile(int(raw["version"]), allocation, penalty, topics)


def matches(term, text):
    return bool(re.search(r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)", text.casefold()))


def personalize(papers, profile, *, encoder=encode_texts):
    """Score already eligible candidates using bounded semantic and lexical signals."""
    if not papers:
        return []
    texts = [f"{p.get('title', '')} {p.get('abstract', '')}" for p in papers]
    vectors = encoder([", ".join(t.terms) for t in profile.topics] + texts)
    references = vectors[:len(profile.topics)]
    enriched = []
    for paper, text, vector in zip(papers, texts, vectors[len(profile.topics):], strict=True):
        scores = {}
        for topic, reference in zip(profile.topics, references, strict=True):
            title_hits = sum(matches(term, paper.get("title", "")) for term in topic.terms)
            hits = sum(matches(term, text) for term in topic.terms)
            lexical = min(1.0, (hits + title_hits) / 4)
            semantic = max(0.0, min(1.0, cosine_similarity(vector, reference)))
            scores[topic.name] = round(topic.weight * (.55 * lexical + .45 * semantic), 6)
        ranked = sorted(profile.topics, key=lambda t: (-scores[t.name], t.name))
        best = ranked[0]
        tags = [t.name for t in ranked if scores[t.name] >= max(.18, .55 * scores[best.name])]
        enriched.append({**paper, "interest_scores": scores, "interest_tags": tags,
                         "interest_group": best.group if tags else "unclassified",
                         "personal_relevance": scores[best.name], "interest_profile_version": profile.version})
    return sorted(enriched, key=lambda p: (-p["personal_relevance"], p.get("url", "")))


def select_diverse(papers, profile, limit):
    """Soft group balancing and tag redundancy penalty; never add rejected papers."""
    remaining = list(papers)
    chosen = []
    counts = {}
    while remaining and len(chosen) < limit:
        def utility(p):
            group = p.get("interest_group")
            target = profile.allocation.get(group, 0)
            deficit = max(0, target - counts.get(group, 0) / max(1, len(chosen)))
            tags = set(p.get("interest_tags", []))
            overlap = max((len(tags & set(q.get("interest_tags", []))) / max(1, len(tags | set(q.get("interest_tags", [])))) for q in chosen), default=0)
            return p["personal_relevance"] + .10 * deficit - profile.diversity_penalty * overlap
        best = min(remaining, key=lambda p: (-utility(p), p.get("url", "")))
        remaining.remove(best)
        chosen.append(best)
        group = best.get("interest_group")
        counts[group] = counts.get(group, 0) + 1
    return chosen + sorted(remaining, key=lambda p: (-p["personal_relevance"], p.get("url", "")))

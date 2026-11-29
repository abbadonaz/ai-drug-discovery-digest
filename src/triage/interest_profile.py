"""Personal relevance is a retrieval preference, not scientific quality."""
from dataclasses import dataclass
from pathlib import Path
import json
import math
import re

from triage.embeddings import encode_texts, cosine_similarity
from triage import embeddings
from triage.methodological_contribution import assess_contribution

DEFAULT_PROFILE = Path("config/research_interests.json")
PROFILE_FIELDS = ("interest_scores", "interest_tags", "interest_group", "personal_relevance", "interest_profile_version", "scientific_relevance", "hybrid_relevance", "scope_class", "ranking_version", "contribution_type", "methodological_score", "transferability_score", "contribution_signals")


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
    scientific_weight: float = .65
    hashed_semantic_weight: float = .15
    diversity_window: float = .12
    transfer_multiplier: float = .65
    max_featured_papers: int = 5
    max_brief_papers: int = 15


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
    profile = Profile(int(raw["version"]), allocation, penalty, topics, **raw.get("ranking", {}), **raw.get("publication", {}))
    for value in (profile.scientific_weight, profile.hashed_semantic_weight, profile.diversity_window, profile.transfer_multiplier):
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError("Invalid ranking weight")
    if type(profile.max_featured_papers) is not int or profile.max_featured_papers < 1 or type(profile.max_brief_papers) is not int or profile.max_brief_papers < 0:
        raise ValueError("Invalid publication budget")
    return profile


def matches(term, text):
    return bool(re.search(r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)", text.casefold()))


def personalize_v1(papers, profile, *, encoder=encode_texts):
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


def select_diverse_v1(papers, profile, limit):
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


DIRECT_CONTEXT = ("drug discovery", "drug design", "cheminformatics", "virtual screening",
                  "protein-ligand", "binding affinity", "binding free energy", "medicinal chemistry",
                  "small-molecule", "qsar", "admet", "bioactivity", "dna-encoded", "dna encoded",
                  "lead optimization", "molecular property prediction", "molecular representation",
                  "molecular embedding", "structure-activity", "biomolecular", "hit identification")
TRANSFER_METHODS = ("active learning", "bayesian optimization", "uncertainty quantification",
                    "conformal prediction", "machine learning", "differential learning",
                    "neural network", "benchmark", "self-driving lab")
OUTSIDE_CONTEXT = ("battery", "batteries", "electrolytes", "energetic materials",
                   "conducting polymers", "mof crystallization", "materials optimization",
                   "zeolitic imidazolate", "patient-level", "patient representation")


def scope_class(paper):
    text = f"{paper.get('title', '')} {paper.get('abstract', '')}"
    if any(matches(t, text) for t in DIRECT_CONTEXT) and not any(matches(t, text) for t in OUTSIDE_CONTEXT):
        return "direct"
    return "transfer" if any(matches(t, text) for t in TRANSFER_METHODS) else "uncertain"


def personalize_v2(papers, profile, *, encoder=encode_texts, backend=None):
    """Rank eligible papers without interpreting topical scores as evidence quality."""
    if not papers:
        return []
    if backend is None:
        backend = "hashed" if embeddings.get_embedding_model() is None else "minilm"
    if backend not in {"hashed", "minilm"}:
        raise ValueError("Unknown embedding backend")
    weight = profile.hashed_semantic_weight if backend == "hashed" else .45
    texts = [f"{p.get('title', '')} {p.get('abstract', '')}" for p in papers]
    vectors = encoder([", ".join(t.terms) for t in profile.topics] + texts)
    references = vectors[:len(profile.topics)]
    enriched = []
    for paper, text, vector in zip(papers, texts, vectors[len(profile.topics):], strict=True):
        scores = {}
        for topic, reference in zip(profile.topics, references, strict=True):
            hits = sum(matches(term, text) for term in topic.terms)
            title_hits = sum(matches(term, paper.get("title", "")) for term in topic.terms)
            lexical = min(1., (hits + title_hits)/4)
            semantic = max(0., min(1., cosine_similarity(vector, reference)))
            if backend == "hashed" and not hits:
                semantic = 0.
            scores[topic.name] = round(topic.weight*((1-weight)*lexical + weight*semantic), 6)
        ranked = sorted(profile.topics, key=lambda t: (-scores[t.name], t.name))
        best = ranked[0]
        tags = [t.name for t in ranked if scores[t.name] >= max(.18, .55*scores[best.name])]
        scope = scope_class(paper)
        raw = max(0., float(paper.get("relevance_score", 0)))
        scientific = raw/(1+raw)
        hybrid = profile.scientific_weight*scientific + (1-profile.scientific_weight)*scores[best.name]
        if scope != "direct":
            hybrid *= profile.transfer_multiplier if scope == "transfer" else profile.transfer_multiplier**2
        enriched.append({**paper, "interest_scores": scores, "interest_tags": tags,
                         "interest_group": best.group if tags else "unclassified",
                         "personal_relevance": scores[best.name], "scientific_relevance": scientific,
                         "hybrid_relevance": round(hybrid, 6), "scope_class": scope,
                         "ranking_version": 2, "interest_profile_version": profile.version})
    return sorted(enriched, key=lambda p: (-p["hybrid_relevance"], p.get("url", "")))


def select_diverse(papers, profile, limit):
    def score(p):
        return p.get("hybrid_relevance", p["personal_relevance"])
    remaining = list(papers)
    chosen, counts = [], {}
    while remaining and len(chosen) < limit:
        highest = max(score(p) for p in remaining)
        pool = [p for p in remaining if highest-score(p) <= profile.diversity_window]
        def utility(p):
            group = p.get("interest_group")
            deficit = max(0., profile.allocation.get(group, 0)-counts.get(group, 0)/max(1,len(chosen)))
            tags = set(p.get("interest_tags", []))
            overlap = max((len(tags & set(q.get("interest_tags", [])))/max(1,len(tags | set(q.get("interest_tags", [])))) for q in chosen), default=0.)
            return score(p) + .05*deficit - profile.diversity_penalty*overlap
        best = min(pool, key=lambda p: (-utility(p), -score(p), p.get("url", "")))
        remaining.remove(best)
        chosen.append(best)
        group = best.get("interest_group")
        counts[group] = counts.get(group, 0)+1
    return chosen + sorted(remaining, key=lambda p: (-score(p), p.get("url", "")))


def personalize(papers, profile, *, encoder=encode_texts, backend=None):
    """Method-first ranking; keep V2 available for historical comparison."""
    enriched = personalize_v2(papers, profile, encoder=encoder, backend=backend)
    if profile.version < 3:
        return enriched
    for paper in enriched:
        assessment = assess_contribution(paper)
        score = (.20 * paper["scientific_relevance"] +
                 .25 * paper["personal_relevance"] +
                 .35 * assessment["methodological_score"] +
                 .20 * assessment["transferability_score"])
        if paper["scope_class"] != "direct":
            score *= profile.transfer_multiplier if paper["scope_class"] == "transfer" else profile.transfer_multiplier**2
        if assessment["contribution_type"] == "routine_application":
            score *= .45
        paper.update(assessment, hybrid_relevance=round(score, 6), ranking_version=3)
    return sorted(enriched, key=lambda p: (-p["hybrid_relevance"], p.get("url", "")))

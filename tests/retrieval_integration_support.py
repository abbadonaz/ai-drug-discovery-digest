"""Offline transport/evaluation support; never imported by production code.

Provider items are synthetic. Archived relevance records retain their original
text and source assertions; their labels are provisional, not expert ground truth.
"""
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape

import requests

from digest_core.cache import JsonSourceCache
from digest_core.models import PipelinePaths, PipelineSettings, PaperRecord
from evidence.pipeline import EvidencePreparationPipeline
from pipeline.research_pipeline import ResearchDigestPipeline
from sources import arxiv, chemrxiv, pubmed
from sources.cache_policy import production_cache_policies
from sources.retrieval import LiteratureRetriever, PaperSource
from triage import clustering, embeddings, filtering
from triage.scoring import rank_papers
from web.publishing import DigestPublisher


FIXTURES = Path(__file__).parent / "fixtures/retrieval"
NOW = datetime(2026, 4, 7, 12, tzinfo=timezone.utc)
RELEVANT_ABSTRACT = (
    "Graph neural networks predict molecular properties and ADMET for drug discovery. "
    "Active learning prioritizes compounds for protein-ligand virtual screening and "
    "binding affinity prediction with explicit uncertainty quantification."
)
EMPTY_FEED = '<rss version="2.0"><channel/></rss>'


def load_scenarios() -> list[dict]:
    return json.loads((FIXTURES / "integration-scenarios.json").read_text(encoding="utf-8"))["scenarios"]


def load_relevance() -> dict:
    return json.loads((FIXTURES / "relevance-baseline.json").read_text(encoding="utf-8"))


def freeze_hash_backend(monkeypatch) -> None:
    """Use the production hashed fallback; never replace scores or thresholds."""
    monkeypatch.setattr(embeddings, "get_embedding_model", lambda: None)
    filtering.get_interest_embedding.cache_clear()


def _entry(index=0, **updates) -> dict:
    return {
        "title": "Active learning for molecular design", "summary": RELEVANT_ABSTRACT,
        "url": f"https://example.invalid/chemrxiv/{index}",
        "published": "Mon, 06 Apr 2026 12:00:00 GMT", **updates,
    }


def _feed(entries: list[dict]) -> str:
    items = []
    for entry in entries:
        items.append("<item>" + "".join(
            f"<{tag}>{escape(str(entry[field]))}</{tag}>" for tag, field in (
                ("title", "title"), ("description", "summary"), ("link", "url"), ("pubDate", "published")))
            + "<doi>10.26434/synthetic-rss.v1</doi><version>1</version></item>")
    return '<rss version="2.0"><channel>' + "".join(items) + "</channel></rss>"


def _crossref(index: int) -> dict:
    return {
        "DOI": f"10.26434/synthetic-{index}.v1", "preprint_id": f"synthetic-{index}", "version": 1,
        "title": ["<b>Active learning</b> for molecular design"],
        "abstract": "<p>" + RELEVANT_ABSTRACT + " H<sub>2</sub>O.</p>",
        "published": {"date-parts": [[2026, 4, 6]]},
        "URL": f"https://example.invalid/crossref/{index}",
    }


def _http_error(status=403):
    return requests.HTTPError("Synthetic provider failure", response=SimpleNamespace(status_code=status))


def install_transports(monkeypatch, scenario: dict) -> dict:
    """Mock provider transport boundaries; run real adapters and local gates."""
    trace = {"arxiv": [], "pubmed_search": [], "pubmed_fetch": [], "chemrxiv": []}
    kind = scenario["arxiv"]

    class ArxivClient:
        def __init__(self, **kwargs):
            self.options = kwargs

        def results(self, search):
            trace["arxiv"].append({"limit": search.max_results, "query": search.query})
            if kind == "failed":
                raise requests.Timeout("Synthetic arXiv failure")
            if kind == "empty":
                return
            values = [
                SimpleNamespace(title="Graph neural networks for drug discovery", summary=RELEVANT_ABSTRACT,
                    entry_id="https://example.invalid/arxiv/seen", published=NOW, updated=NOW,
                    authors=[SimpleNamespace(name="Synthetic Author")], pdf_url=None),
                SimpleNamespace(title="Road traffic sign recognition", summary="Camera images of traffic signs on highways.",
                    entry_id="https://example.invalid/arxiv/irrelevant", published=NOW, updated=NOW,
                    authors=[], pdf_url=None),
            ]
            if kind == "mixed":
                values += [SimpleNamespace(**{**vars(values[0]), "entry_id": "https://example.invalid/arxiv/old",
                                               "published": datetime(2024, 1, 1, tzinfo=timezone.utc)}),
                           SimpleNamespace(**{**vars(values[0]), "title": ""})]
            for value in values[:search.max_results]:
                yield value
            if kind == "partial":
                raise requests.Timeout("Synthetic arXiv stream interruption")

    monkeypatch.setattr(arxiv.arxiv, "Client", ArxivClient)
    pubmed_kind = scenario["pubmed"]
    count = 0 if pubmed_kind == "empty" else 60 if pubmed_kind == "partial" else 4 if pubmed_kind == "mixed" else 1

    def esearch(**kwargs):
        trace["pubmed_search"].append(kwargs)
        if pubmed_kind == "failed" or pubmed_kind == "partial" and kwargs["retstart"]:
            raise requests.Timeout("Synthetic PubMed search failure")
        offset, size = kwargs["retstart"], kwargs["retmax"]
        return {"Count": str(count), "IdList": [str(i + 1) for i in range(offset, min(count, offset + size))]}

    def efetch(**kwargs):
        trace["pubmed_fetch"].append(kwargs)
        items = []
        for ident in kwargs["id"].split(","):
            abstract = "" if pubmed_kind == "mixed" and ident == "2" else RELEVANT_ABSTRACT
            day = "" if pubmed_kind == "mixed" and ident == "3" else "6"
            year = "2024" if pubmed_kind == "mixed" and ident == "4" else "2026"
            items.append(f"<PubmedArticle><PMID>{ident}</PMID><ArticleTitle>Graph neural networks for ADMET prediction</ArticleTitle>"
                         f"<Abstract><AbstractText>{escape(abstract)}</AbstractText></Abstract>"
                         f"<PubDate><Year>{year}</Year><Month>4</Month><Day>{day}</Day></PubDate></PubmedArticle>")
        xml = "<PubmedArticleSet>" + "".join(items) + "</PubmedArticleSet>"
        return SimpleNamespace(read=lambda: xml)

    monkeypatch.setattr(pubmed.Entrez, "esearch", esearch)
    monkeypatch.setattr(pubmed.Entrez, "read", lambda value: value)
    monkeypatch.setattr(pubmed.Entrez, "efetch", efetch)
    chem_kind = scenario["chemrxiv"]

    def get(url, *, timeout, params=None, headers=None):
        assert timeout == 30
        trace["chemrxiv"].append({"url": url, "params": params})
        if chem_kind == "failed":
            raise requests.Timeout("Synthetic ChemRxiv failure")
        if url == chemrxiv.CHEMRXIV_RSS:
            if chem_kind in {"crossref", "cambridge", "later_failure"}:
                raise _http_error()
            if chem_kind in {"empty", "cap"}:
                text = EMPTY_FEED
            elif chem_kind == "mixed":
                text = _feed([_entry(), _entry(1, title=""), _entry(2, summary=""),
                              _entry(3, title="Urban road signs", summary="A camera benchmark."),
                              _entry(4, published="not a date"), _entry(5, published="Mon, 01 Apr 2024 12:00:00 GMT")])
            else:
                text = _feed([_entry()])
            return SimpleNamespace(raise_for_status=lambda: None, text=text)
        if url == chemrxiv.CAMBRIDGE_COE_RSS:
            text = _feed([_entry(url="https://chemrxiv.org/synthetic-cambridge")]) if chem_kind == "cambridge" else EMPTY_FEED
            return SimpleNamespace(raise_for_status=lambda: None, text=text)
        assert url == chemrxiv.CROSSREF_API_URL
        assert params["filter"] == "from-pub-date:2026-03-31,until-pub-date:2026-04-07,prefix:10.26434"
        assert params["sort"] == "published" and params["order"] == "desc"
        offset, rows = params["offset"], params["rows"]
        total = 201 if chem_kind == "cap" else 60 if chem_kind == "later_failure" else 3 if chem_kind == "crossref" else 0
        if chem_kind == "later_failure" and offset:
            raise _http_error(503)
        items = [_crossref(i) for i in range(offset, min(total, offset + rows))]
        if chem_kind == "crossref":
            items[1].pop("abstract")
            items[1].update(DOI="10.26434/synthetic-0.v2", preprint_id="synthetic-0", version=2)
            items[2].update(title=["Urban road signs"], abstract="A camera benchmark.")
        payload = {"message": {"items": items, "total-results": total}}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

    monkeypatch.setattr(chemrxiv, "_make_session", lambda: SimpleNamespace(get=get))
    return trace


def make_retriever(cache_dir: Path, *, retries=1) -> LiteratureRetriever:
    settings = PipelineSettings()
    policies = production_cache_policies(settings)
    return LiteratureRetriever([
        PaperSource("arXiv", lambda window: arxiv.fetch_arxiv_papers(7, settings.arxiv_max_results, reference_time=window.end),
                    accepts_window=True, cache_policy=policies["arxiv"]),
        PaperSource("PubMed", lambda window: pubmed.fetch_pubmed_papers(7, settings.pubmed_max_results, reference_time=window.end),
                    accepts_window=True, cache_policy=policies["pubmed"]),
        PaperSource("ChemRxiv", lambda window: chemrxiv.fetch_chemrxiv_papers(7, reference_time=window.end),
                    accepts_window=True, cache_policy=policies["chemrxiv"]),
    ], cache=JsonSourceCache(cache_dir), reference_time=NOW, days_back=7, retry_attempts=retries)


def make_pipeline(retriever: LiteratureRetriever, settings: PipelineSettings | None = None):
    """Exercise actual selection/budget/ranking/publishing; replace evidence I/O and generation."""
    settings = settings or PipelineSettings()

    class Evidence:
        def build_featured_record(self, paper):
            return {**paper, "sentences": [paper["abstract"]], "context": paper["abstract"], "evidence_mode": "abstract_only"}

    def summaries(papers):
        return [{**paper, "tldr": paper["abstract"], "generation_mode": "extractive_fallback"} for paper in papers]

    paths = PipelinePaths()
    return ResearchDigestPipeline(retriever,
        EvidencePreparationPipeline(Evidence(), settings.max_featured_papers, settings.max_brief_papers),
        DigestPublisher(paths), paths, settings, summaries,
        narrative_generator=lambda _: "Synthetic offline integration: no scientific synthesis performed.")


def binary_metrics(cases: list[dict], accepted_ids: set[str]) -> dict:
    labeled = [case for case in cases if case["label"] != "borderline"]
    tp = [c["id"] for c in labeled if c["label"] == "relevant" and c["id"] in accepted_ids]
    fp = [c["id"] for c in labeled if c["label"] == "irrelevant" and c["id"] in accepted_ids]
    fn = [c["id"] for c in labeled if c["label"] == "relevant" and c["id"] not in accepted_ids]
    tn = [c["id"] for c in labeled if c["label"] == "irrelevant" and c["id"] not in accepted_ids]
    return {"tp": len(tp), "fp": len(fp), "fn": len(fn), "tn": len(tn),
            "precision": len(tp) / (len(tp) + len(fp)) if tp or fp else None,
            "recall": len(tp) / (len(tp) + len(fn)) if tp or fn else None,
            "false_positive_ids": fp, "false_negative_ids": fn}


def evaluate_relevance(cases: list[dict]) -> dict:
    """No production gate/score substitutions; use the existing hashed fallback."""
    papers = [PaperRecord.model_validate({**case["paper"], "fixture_id": case["id"]}).to_dict() for case in cases]
    events = []

    class Capture(logging.Handler):
        def emit(self, record):
            if record.getMessage().startswith("Filter fallback activated"):
                events.append(record.getMessage())

    handler = Capture()
    previous_level = filtering.logger.level
    filtering.logger.addHandler(handler)
    filtering.logger.setLevel(logging.INFO)
    try:
        filtered = filtering.filter_relevant_papers(papers)
    finally:
        filtering.logger.removeHandler(handler)
        filtering.logger.setLevel(previous_level)
    settings = PipelineSettings()
    clustered, candidates = clustering.cluster_and_select_papers(filtered, settings)
    featured = candidates[:settings.max_featured_papers]
    # Source abstracts stand in for generated summaries for this ordering probe.
    # This is a deterministic score trace, not an assessment of LLM summaries.
    ranked = rank_papers([{**p, "tldr": p["abstract"]} for p in featured])
    selected_ids = {p["fixture_id"] for p in filtered}
    featured_ids = {p["fixture_id"] for p in featured}
    case_by_id = {case["id"]: case for case in cases}
    decisions = []
    for paper in papers:
        ident = paper["fixture_id"]
        topic = filtering.classify_topic(paper)
        text = f"{paper['title']} {paper['abstract']}"
        decisions.append({"id": ident, "label": case_by_id[ident]["label"], "kind": case_by_id[ident]["kind"],
            "title": paper["title"], "filtered_in": ident in selected_ids, "featured": ident in featured_ids,
            "topic": topic, "positive_score": filtering.field_signal_score(paper),
            "topic_total": sum(filtering.score_topics(paper).values()),
            "weak_docking": filtering.is_weak_docking_match(text),
            "generic_biomedical": filtering.is_generic_biomedical_match(text),
            "topic_precision_passed": filtering.passes_topic_precision_gate(paper, topic)})
    return {"input_count": len(papers), "filtered_count": len(filtered), "featured_count": len(featured),
        "backend": "production_hashed_fallback", "hash_seed": "0", "fallback_activated": bool(events),
        "filtered_order": [p["fixture_id"] for p in filtered], "candidate_order": [p["fixture_id"] for p in candidates],
        "ranked_featured_order": [{"id": p["fixture_id"], "score": p["score"]} for p in ranked],
        "featured_ids": [p["fixture_id"] for p in featured], "filtered_metrics": binary_metrics(cases, selected_ids),
        "featured_metrics": binary_metrics(cases, featured_ids),
        "archived_filtered_metrics": binary_metrics([c for c in cases if c["kind"] == "archived_record"], selected_ids),
        "borderline_retained": [c["id"] for c in cases if c["label"] == "borderline" and c["id"] in selected_ids],
        "relevant_lost_at_featured_budget": [c["id"] for c in cases if c["label"] == "relevant" and c["id"] in selected_ids - featured_ids],
        "decisions": decisions}


def freeze_historical_relevance_backend(monkeypatch):
    """Replay frozen Phase 3.4D ordering using its original vocabulary/hash.

    Only historical replay tests use this adapter. Current acceptance and
    personalized comparison use the actual stable production fallback.
    """
    import os
    import numpy as np
    from triage import topics
    if os.environ.get("PYTHONHASHSEED") != "0":
        raise AssertionError("Historical replay requires PYTHONHASHSEED=0 at interpreter start")
    vocabulary = json.loads((ROOT / "tests/fixtures/retrieval/historical-vocabulary.json").read_text(encoding="utf-8"))
    freeze_hash_backend(monkeypatch)
    def historical_vector(text):
        vector = np.zeros(embeddings.HASH_DIM, dtype=float)
        for token in embeddings.TOKEN_PATTERN.findall((text or "").lower()):
            vector[hash(token) % embeddings.HASH_DIM] += 1
        norm = np.linalg.norm(vector)
        return vector / norm if norm else vector
    monkeypatch.setattr(embeddings, "_hashed_text_vector", historical_vector)
    monkeypatch.setattr(topics, "TOPICS", vocabulary["TOPIC_KEYWORDS"])
    monkeypatch.setattr(topics, "DOMAIN_SIGNAL_TERMS", vocabulary["DOMAIN_SIGNAL_TERMS"])
    monkeypatch.setattr(filtering, "FIELD_KEYWORDS", vocabulary["FIELD_KEYWORDS"])
    monkeypatch.setattr(filtering, "COMPUTATIONAL_CONTEXT_TERMS", vocabulary["COMPUTATIONAL_CONTEXT_TERMS"])
    monkeypatch.setattr(filtering, "INTEREST_TEXT", ", ".join(term for terms in vocabulary["TOPIC_KEYWORDS"].values() for term in terms))
    filtering.get_interest_embedding.cache_clear()

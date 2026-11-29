from dataclasses import replace
from digest_core.cache import JsonSourceCache
from digest_core.config import (
    INCLUDE_SEEN_PAPERS,
    LITERATURE_DAYS_BACK,
    MAX_BRIEF_PAPERS,
    MAX_FEATURED_PAPERS,
    PROCESS_ALL_WHEN_NO_NEW,
)
from digest_core.logging import RunLogger
from digest_core.models import PipelinePaths, PipelineSettings
from evidence.download_pdfs import download_pdf
from evidence.pdf_extract import extract_pdf_text
from evidence.pdf_sections import build_paper_context, extract_sections
from evidence.pipeline import (
    EvidenceBuilderDependencies,
    EvidencePreparationPipeline,
    FeaturedPaperEvidenceBuilder,
    build_abstract_record as _build_abstract_record,
    is_informative_abstract as _is_informative_abstract,
    make_brief_record as _make_brief_record,
    normalize_text as _normalize_text,
)
from evidence.selector import has_sufficient_summary_evidence
from evidence.sentence_ranker import rank_sentences
from pipeline.research_pipeline import ResearchDigestPipeline
from sources.arxiv import fetch_arxiv_papers
from sources.chemrxiv import fetch_chemrxiv_papers
from sources.dates import parse_publication_date
from sources.pubmed import fetch_pubmed_papers
from sources.retrieval import LiteratureRetriever, PaperSource
from sources.cache_policy import production_cache_policies
from summarization.llm import summarize_papers
from summarization.narrative import generate_weekly_narrative
from web.publishing import DigestPublisher
import os
from triage.embeddings import get_embedding_model
from triage.interest_profile import load_profile
from digest_core.atomic import PublicationRollbackError
from digest_core.config import FULL_TEXT_FIRST, ABSTRACT_FALLBACK_POLICY
from evidence.full_text import retrieve_full_text


RAW_PATH = "data/raw_papers.json"
FILTERED_PATH = "data/filtered_papers.json"
SENTENCES_PATH = "data/paper_sentences.json"
SUMMARIES_PATH = "data/summaries.json"

POSTS_DIR = "docs/posts"
INDEX_PATH = "docs/index.html"
ARCHIVE_PATH = "docs/archive.html"


def ensure_dirs():
    DigestPublisher(_default_paths()).ensure_dirs()


def save_weekly_post(html):
    return DigestPublisher(_default_paths()).save_weekly_post(html)


def save_latest_post(html):
    DigestPublisher(_default_paths()).save_latest_post(html)


def build_navigation_index(summaries, latest_post_filename):
    return DigestPublisher(_default_paths()).build_navigation_index(summaries, latest_post_filename)


def rebuild_archive():
    DigestPublisher(_default_paths()).rebuild_archive()


def build_featured_paper_record(paper):
    dependencies = EvidenceBuilderDependencies(
        download_pdf=download_pdf,
        extract_pdf_text=extract_pdf_text,
        extract_sections=extract_sections,
        build_paper_context=build_paper_context,
        rank_sentences=rank_sentences,
        evidence_validator=has_sufficient_summary_evidence,
    )
    return FeaturedPaperEvidenceBuilder(dependencies).build_featured_record(paper)


def _default_paths():
    return PipelinePaths(
        raw_papers=RAW_PATH,
        filtered_papers=FILTERED_PATH,
        clustered_papers="data/clustered_papers.json",
        paper_sentences=SENTENCES_PATH,
        summaries=SUMMARIES_PATH,
        posts_dir=POSTS_DIR,
        index=INDEX_PATH,
        archive=ARCHIVE_PATH,
    )


def _default_settings():
    return PipelineSettings(
        days_back=LITERATURE_DAYS_BACK,
        max_featured_papers=MAX_FEATURED_PAPERS,
        max_brief_papers=MAX_BRIEF_PAPERS,
        process_all_when_no_new=PROCESS_ALL_WHEN_NO_NEW,
        include_seen_papers=INCLUDE_SEEN_PAPERS,
    )


def build_pipeline():
    paths = _default_paths()
    settings = _default_settings()
    interest_profile = load_profile(os.getenv("DIGEST_INTEREST_PROFILE", "config/research_interests.json")) if os.getenv("DIGEST_PERSONALIZED", "false").lower() == "true" else None
    if interest_profile is not None:
        settings = replace(settings,
            max_featured_papers=int(os.getenv("MAX_FEATURED_PAPERS", str(interest_profile.max_featured_papers))),
            max_brief_papers=int(os.getenv("MAX_BRIEF_PAPERS", str(interest_profile.max_brief_papers))))
    reference_time = None
    if reference_value := os.getenv("LITERATURE_REFERENCE_TIME"):
        reference_time, error = parse_publication_date(reference_value)
        if error:
            raise ValueError("LITERATURE_REFERENCE_TIME must be a timezone-aware timestamp")
    cache_policies = production_cache_policies(settings)
    logger = RunLogger()
    embedding_backend = "minilm" if get_embedding_model() is not None else "hashed_fallback"
    if os.getenv("DIGEST_REQUIRE_EMBEDDINGS", "false").lower() == "true" and embedding_backend != "minilm":
        raise RuntimeError("Required local embedding model is unavailable")
    runtime_metadata = {"embedding_backend": embedding_backend, "generation_policy": "fallback_allowed"}
    logger.info("runtime", "capabilities", **runtime_metadata)

    retriever = LiteratureRetriever(
        [
            PaperSource(
                "arXiv",
                lambda window: fetch_arxiv_papers(
                    days_back=settings.days_back,
                    reference_time=window.end,
                    max_results=settings.arxiv_max_results,
                ),
                cache_key="arxiv",
                accepts_window=True,
                cache_policy=cache_policies["arxiv"],
                sdk_retry_error_types=frozenset({"HTTPError", "UnexpectedEmptyPageError", "ConnectionError", "ConnectTimeout"}),
            ),
            PaperSource(
                "PubMed",
                lambda window: fetch_pubmed_papers(
                    days_back=settings.days_back,
                    reference_time=window.end,
                    max_results=settings.pubmed_max_results,
                ),
                cache_key="pubmed",
                accepts_window=True,
                cache_policy=cache_policies["pubmed"],
                sdk_retry_error_types=frozenset({"HTTPError", "URLError"}),
            ),
            PaperSource(
                "ChemRxiv",
                lambda window: fetch_chemrxiv_papers(days_back=settings.days_back, reference_time=window.end),
                cache_key="chemrxiv",
                accepts_window=True,
                cache_policy=cache_policies["chemrxiv"],
            ),
        ],
        cache=JsonSourceCache(),
        days_back=settings.days_back,
        cache_ttl_hours=settings.source_cache_ttl_hours,
        retry_attempts=settings.source_retry_attempts,
        logger=logger,
        reference_time=reference_time,
    )

    evidence_dependencies = EvidenceBuilderDependencies(
        retrieve_full_text=retrieve_full_text if FULL_TEXT_FIRST else None,
        download_pdf=download_pdf,
        extract_pdf_text=extract_pdf_text,
        extract_sections=extract_sections,
        build_paper_context=build_paper_context,
        rank_sentences=rank_sentences,
        evidence_validator=has_sufficient_summary_evidence,
    )
    evidence_pipeline = EvidencePreparationPipeline(
        FeaturedPaperEvidenceBuilder(evidence_dependencies, strategy="section_aware" if FULL_TEXT_FIRST else "legacy",
                                     summary_format="scientific_sections" if FULL_TEXT_FIRST else None,
                                     fallback_policy=ABSTRACT_FALLBACK_POLICY),
        max_featured_papers=settings.max_featured_papers,
        max_brief_papers=settings.max_brief_papers,
    )

    if interest_profile is not None:
        runtime_metadata["interest_profile_version"] = interest_profile.version

    return ResearchDigestPipeline(
        retriever=retriever,
        evidence_pipeline=evidence_pipeline,
        publisher=DigestPublisher(paths),
        paths=paths,
        settings=settings,
        summarizer=summarize_papers,
        narrative_generator=generate_weekly_narrative,
        logger=logger,
        runtime_metadata=runtime_metadata,
        interest_profile=interest_profile,
    )


def main():
    try:
        result = build_pipeline().run()
    except Exception as error:
        RunLogger(run_id=os.getenv("DIGEST_RUN_ID")).error(
            "pipeline", "fatal", error_type=type(error).__name__,
            recovery_required=isinstance(error, PublicationRollbackError),
        )
        return 1
    if result.retrieval.get("outcome") == "failed" or result.status == "failed":
        return 1
    return 0 if result.weekly_post and result.status == "published" else 2


if __name__ == "__main__":
    raise SystemExit(main())

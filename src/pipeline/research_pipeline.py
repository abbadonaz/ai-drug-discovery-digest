from pipeline import deduplication
from pipeline.deduplication import split_new_and_seen_papers
from digest_core.atomic import publication_lock
from pathlib import Path
import json
import os
import uuid
from triage.filtering import filter_relevant_papers
from summarization.narrative import generate_weekly_narrative
from triage.clustering import build_cluster_overviews, cluster_and_select_papers
from triage.scoring import rank_papers
from triage.interest_profile import PROFILE_FIELDS, personalize, select_diverse
from digest_core.logging import NullRunLogger
from digest_core.models import PipelineRunResult
from digest_core.config import MAX_SUMMARY_CONTEXT_CHARS, EVIDENCE_CHAR_BUDGET, EVIDENCE_MAX_PASSAGES


class ResearchDigestPipeline:
    def __init__(
        self,
        retriever,
        evidence_pipeline,
        publisher,
        paths,
        settings,
        summarizer,
        relevance_filter=filter_relevant_papers,
        paper_ranker=rank_papers,
        narrative_generator=generate_weekly_narrative,
        cluster_selector=cluster_and_select_papers,
        logger=None,
        runtime_metadata=None,
        interest_profile=None,
    ):
        self.retriever = retriever
        self.evidence_pipeline = evidence_pipeline
        self.publisher = publisher
        self.paths = paths
        self.settings = settings
        self.summarizer = summarizer
        self.relevance_filter = relevance_filter
        self.paper_ranker = paper_ranker
        self.narrative_generator = narrative_generator
        self.cluster_selector = cluster_selector
        self.logger = logger or NullRunLogger()
        self.runtime_metadata = runtime_metadata or {}
        self.interest_profile = interest_profile

    def run(self):
        with publication_lock(Path(self.paths.index).parent / ".publication.lock"):
            return self._run()

    def _run(self):
        run_id = os.getenv("DIGEST_RUN_ID") or uuid.uuid4().hex
        if hasattr(self.logger, "run_id"):
            self.logger.run_id = run_id
        artifacts = {}
        def stage_json(data, path):
            artifacts[path] = json.dumps(data, indent=2, ensure_ascii=False)
        run_timer = self.logger.timer("pipeline")
        self.publisher.ensure_dirs()

        fetched_papers = self.retriever.fetch_all()
        retrieval = getattr(self.retriever, "last_report", None) or {"outcome": "unknown"}
        self.logger.info("retrieval", "papers_fetched", count=len(fetched_papers), health=retrieval)
        if retrieval["outcome"] == "failed":
            self.logger.error("pipeline", "halted_retrieval_failed")
            result = PipelineRunResult(0, 0, 0, 0, 0, retrieval=retrieval, status="failed", run_id=run_id)
            run_timer.finish(**result.__dict__)
            return result

        papers_to_process, new_count = self._select_papers_to_process(fetched_papers)
        stage_json(papers_to_process, self.paths.raw_papers)

        if not papers_to_process:
            self.logger.warning("pipeline", "halted_no_papers")
            result = PipelineRunResult(
                status="no_publication", run_id=run_id,
                retrieval=retrieval,
                fetched_count=len(fetched_papers),
                new_count=new_count,
                filtered_count=0,
                featured_count=0,
                brief_count=0,
            )
            run_timer.finish(**result.__dict__)
            return result

        filter_timer = self.logger.timer("filtering")
        filtered = self.relevance_filter(papers_to_process)
        filter_timer.finish(input_count=len(papers_to_process), output_count=len(filtered))
        stage_json(filtered, self.paths.filtered_papers)

        selection_input = deduplication.deduplicate_papers(filtered)
        self.logger.info("deduplication", "eligible_identities", input_count=len(filtered), output_count=len(selection_input))
        cluster_overviews = {}
        if self.settings.enable_cluster_selection:
            cluster_timer = self.logger.timer("clustering")
            clustered, selection_input = self.cluster_selector(selection_input, self.settings)
            cluster_overviews = build_cluster_overviews(clustered)
            cluster_timer.finish(cluster_count=len(cluster_overviews), selected_count=min(len(selection_input), self.settings.max_featured_papers))
            if self.interest_profile is None:
                stage_json(clustered, self.paths.clustered_papers)

        if self.interest_profile is not None:
            selection_input = personalize(selection_input, self.interest_profile)
            selection_input = select_diverse(selection_input, self.interest_profile, self.settings.max_featured_papers)
            for paper in selection_input:
                paper.update(analysis_depth='extended_v1',
                             evidence_char_budget=min(MAX_SUMMARY_CONTEXT_CHARS, max(EVIDENCE_CHAR_BUDGET, 5600)),
                             evidence_max_passages=max(EVIDENCE_MAX_PASSAGES, 10))
            stage_json(selection_input, self.paths.clustered_papers)
            self.logger.info("personalization", "ranked", count=len(selection_input), profile_version=self.interest_profile.version)
        selection_metadata = {paper["url"]: paper for paper in selection_input}
        evidence_timer = self.logger.timer("evidence")
        featured, brief = (self.evidence_pipeline.prepare(selection_input, prefer_full_text=True)
                           if self.interest_profile is not None and self.interest_profile.version >= 4
                           else self.evidence_pipeline.prepare(selection_input))
        self._attach_cluster_overviews(featured, cluster_overviews)
        if self.interest_profile is not None:
            for paper in featured + brief:
                original = selection_metadata.get(paper["url"], {})
                paper.update({key: original[key] for key in PROFILE_FIELDS if key in original})
        evidence_timer.finish(featured_count=len(featured), brief_count=len(brief))
        stage_json(featured, self.paths.paper_sentences)

        if not featured:
            self.logger.warning("pipeline", "halted_no_featured_evidence")
            result = PipelineRunResult(
                status="no_publication", run_id=run_id,
                retrieval=retrieval,
                fetched_count=len(fetched_papers),
                new_count=new_count,
                filtered_count=len(filtered),
                featured_count=0,
                brief_count=len(brief),
            )
            run_timer.finish(**result.__dict__)
            return result

        summaries = self._summarize_and_rank(featured, brief)
        stage_json(summaries, self.paths.summaries)

        narrative_timer = self.logger.timer("narrative")
        narrative = self.narrative_generator(summaries)
        narrative_timer.finish(summary_count=len(summaries), chars=len(narrative or ""))

        publish_timer = self.logger.timer("publishing")
        # Only papers actually included in this digest become seen. Stage the
        # merged history in the same rollback boundary as HTML and snapshots.
        stage_json(deduplication.archive_with_seen(summaries), deduplication.ARCHIVE_FILE)
        weekly_post = self.publisher.publish(
            summaries, narrative, artifacts=artifacts, run_id=run_id,
            metadata={"retrieval": retrieval, **self.runtime_metadata,
                      **({'interest_profile_version': self.interest_profile.version} if self.interest_profile is not None else {})},
        )
        publish_timer.finish(weekly_post=weekly_post)

        result = PipelineRunResult(
            status="published", run_id=run_id,
            retrieval=retrieval,
            fetched_count=len(fetched_papers),
            new_count=new_count,
            filtered_count=len(filtered),
            featured_count=len(featured),
            brief_count=len(brief),
            weekly_post=weekly_post,
        )
        run_timer.finish(**result.__dict__)
        return result

    def _attach_cluster_overviews(self, papers, cluster_overviews):
        for paper in papers:
            cluster_id = paper.get("cluster_id")
            if cluster_id in cluster_overviews:
                paper["cluster_overview"] = cluster_overviews[cluster_id]

    def _select_papers_to_process(self, fetched_papers):
        new_papers, seen_papers = split_new_and_seen_papers(fetched_papers)
        self.logger.info("deduplication", "completed", new_count=len(new_papers), seen_count=len(seen_papers))

        if self.settings.include_seen_papers:
            return fetched_papers, len(new_papers)
        if new_papers:
            return new_papers, len(new_papers)

        if self.settings.process_all_when_no_new:
            self.logger.info("deduplication", "rebuilding_from_seen")
            return seen_papers, 0

        return [], 0

    def _summarize_and_rank(self, featured, brief):
        summary_timer = self.logger.timer("summarization")
        try:
            summaries = self.summarizer(featured)
        except Exception as error:
            self.logger.error("summarization", "failed", error=str(error))
            summaries = [
                {
                    "title": paper["title"],
                    "url": paper["url"],
                    "topic": paper.get("topic", "Other"),
                    "tldr": "Automatic summarization failed for this paper, so please review the original source directly.",
                    "cluster_id": paper.get("cluster_id"),
                    "cluster_label": paper.get("cluster_label"),
                    "cluster_size": paper.get("cluster_size"),
                    "cluster_overview": paper.get("cluster_overview"),
                    "provenance": [],
                    "generation_mode": "unavailable",
                    "evidence_mode": paper.get("evidence_mode", "unknown"),
                }
                for paper in featured
            ]

        identity_by_url = {paper["url"]: paper for paper in featured}
        for summary in summaries:
            original = identity_by_url.get(summary.get("url"), {})
            summary.update({key: original[key] for key in deduplication.IDENTITY_FIELDS if key in original})
        if self.interest_profile is not None:
            for summary in summaries:
                original = identity_by_url.get(summary.get("url"), {})
                summary.update({key: original[key] for key in PROFILE_FIELDS if key in original})
                summary["score"] = original.get("hybrid_relevance", original.get("personal_relevance", 0))
                if original.get('analysis_depth') and summary.get('summary_format') == 'scientific_sections':
                    summary['analysis_depth'] = original['analysis_depth']
                if "selection_score" in original:
                    summary["selection_score"] = original["selection_score"]
            order = {paper["url"]: i for i, paper in enumerate(featured)}
            summaries.sort(key=lambda paper: order.get(paper["url"], len(order)))
        else:
            summaries = self.paper_ranker(summaries)

        for paper in brief:
            summaries.append({
                **{key: paper[key] for key in (*deduplication.IDENTITY_FIELDS, *PROFILE_FIELDS, "full_text_retrieval", "full_text_fallback_reason", "extraction_diagnostics", "selection_diagnostics") if key in paper},
                "title": paper["title"],
                "url": paper["url"],
                "topic": paper.get("topic", "Other"),
                "cluster_id": paper.get("cluster_id"),
                "cluster_label": paper.get("cluster_label"),
                "cluster_size": paper.get("cluster_size"),
                "tldr": "",
                "brief": True,
                "score": 0,
                "provenance": [],
                "generation_mode": "not_generated",
                "evidence_mode": paper.get("evidence_mode", "unknown"),
            })

        summary_timer.finish(featured_count=len(featured), brief_count=len(brief), total_count=len(summaries))
        return summaries

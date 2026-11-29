"""Synthetic provider/PDF/model boundaries around current production orchestration."""
from datetime import date, datetime, timezone
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from digest_core.models import PipelinePaths, PipelineSettings
from digest_core.publication import verify_manifest
from evidence.pdf_document import extract_pdf_document
from evidence.pipeline import EvidenceBuilderDependencies, EvidencePreparationPipeline, FeaturedPaperEvidenceBuilder
from evidence.section_selection import build_section_payload
from pipeline import deduplication
from pipeline.research_pipeline import ResearchDigestPipeline
from retrieval_integration_support import freeze_hash_backend, install_transports, load_scenarios, make_retriever
from sources import arxiv, chemrxiv, pubmed
from summarization import llm, narrative, providers, scientific_summary
from web.publishing import DigestPublisher


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/retrieval/digest-acceptance.json"
STAMP = datetime(2026, 4, 7, 12, tzinfo=timezone.utc)
SAFE_NARRATIVE = (
    "The synthetic summaries concern graph-based molecular property prediction. "
    "They describe retrospective scaffold evaluations. These computational results "
    "do not establish experimental binding or clinical utility."
)
BAD_NARRATIVE = "These compounds cure cancer in humans."
UNRELATED_URL = "https://example.invalid/unrelated-paper"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def source_text(key):
    paper = load_fixture()["papers"][key]
    dataset = paper["dataset"]
    return {
        "abstract": (f"This synthetic study uses graph neural networks for molecular property prediction on fictional {dataset}. "
            "Active learning prioritizes compounds for computational drug discovery. "
            "Retrospective scaffold evaluation compares molecular predictions against a random forest baseline."),
        "methods": f"A graph neural network predicts molecular solubility using compound descriptors on fictional {dataset}.",
        "validation": (f"The {dataset} benchmark contains 1000 compounds. Scaffold training and test splits "
                       "were used in retrospective validation; the protocol was not prospective."),
        "results": (f"On the {dataset} scaffold test split, graph model RMSE decreased from {paper['baseline']} "
            f"to {paper['result']} log mol/L versus a random forest baseline. "
            f"No improvement occurred on {dataset}-Secondary, and no statistical significance test was reported."),
        "limitations": ("No external validation or experimental binding assay was performed. Dataset bias and "
                         "distribution shift limit generalization beyond the tested molecular series."),
        "conclusion": ("The molecular prediction workflow prioritizes compounds for computational follow-up. "
                       "Predictions are not measured biological activity."),
    }


def write_documents(folder):
    spec = importlib.util.spec_from_file_location("acceptance_pdf_writer", ROOT / "tests/fixtures/evidence/make_pdf.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key in load_fixture()["papers"]:
        text = source_text(key)
        pages = [
            [(40, 765, "SYNTHETIC ACCEPTANCE FIXTURE - NOT A REAL PAPER", None),
             (40, 700, "Abstract", None), (40, 675, text["abstract"], 95),
             (40, 560, "1 Methods", None), (40, 535, text["methods"], 95),
             (40, 450, "1.1 Training and Validation", None), (40, 425, text["validation"], 95)],
            [(40, 765, "SYNTHETIC ACCEPTANCE FIXTURE - NOT A REAL PAPER", None),
             (40, 700, "2 Results", None), (40, 675, text["results"], 95),
             (40, 550, "3 Limitations", None), (40, 525, text["limitations"], 95),
             (40, 430, "4 Conclusion", None), (40, 405, text["conclusion"], 95),
             (40, 315, "References", None),
             (40, 290, "Fictional bibliography. This citation is not scientific evidence and must not enter the summary.", 95)],
        ]
        paths[key] = folder / (key + ".pdf")
        module.write_pdf(paths[key], pages)
    return paths


def install_fixture_transports(patch, scenario, include_irrelevant=True):
    base_id = ("all_empty" if scenario == "all_empty" else "all_failed" if scenario == "all_failed"
               else "date_and_metadata" if scenario == "date_and_metadata"
               else "rss_403_crossref" if scenario in {"rss_crossref_fallback", "duplicate_work"}
               else scenario if scenario in {"cambridge_fallback", "later_crossref_failure", "cap_truncation"} else "healthy")
    case = dict(next(c for c in load_scenarios() if c["id"] == base_id))
    if scenario == "arxiv_partial":
        case["arxiv"] = "partial"
    trace = install_transports(patch, case)
    specs = load_fixture()["papers"]
    def content(key):
        title, abstract = specs[key]["title"], source_text(key)["abstract"]
        if scenario == "insufficient_evidence":
            abstract = title
        if scenario == "all_rejected":
            title, abstract = "Road traffic routing", "Camera traffic routing decisions on urban roads."
        return title, abstract
    original_results = arxiv.arxiv.Client.results
    def results(self, search):
        for item in original_results(self, search):
            if item.entry_id.endswith("/irrelevant") and not include_irrelevant:
                continue
            if not item.entry_id.endswith("/irrelevant") and item.title:
                item.title, item.summary = content("A")
            yield item
    patch.setattr(arxiv.arxiv.Client, "results", results)
    original_fetch = pubmed.Entrez.efetch
    def efetch(**kwargs):
        root = ET.fromstring(original_fetch(**kwargs).read())
        for article in root:
            title = article.find(".//ArticleTitle")
            if title is not None and title.text:
                title.text = content("B")[0]
            abstract = article.find(".//AbstractText")
            if abstract is not None and abstract.text:
                abstract.text = content("B")[1]
            ids = ET.SubElement(article, "ArticleIdList")
            ET.SubElement(ids, "ArticleId", {"IdType": "doi"}).text = specs["B"]["doi"]
        return SimpleNamespace(read=lambda: ET.tostring(root, encoding="unicode"))
    patch.setattr(pubmed.Entrez, "efetch", efetch)
    original_session = chemrxiv._make_session
    def get(url, **kwargs):
        response = original_session().get(url, **kwargs)
        if kwargs.get("params") is not None:
            payload = response.json()
            for index, item in enumerate(payload["message"]["items"]):
                if item["title"] == ["Urban road signs"]:
                    continue
                key = "B" if scenario == "duplicate_work" and index == 0 else "C"
                item["title"] = [content(key)[0]]
                if "abstract" in item:
                    item["abstract"] = content(key)[1]
                if scenario == "duplicate_work" and index == 0:
                    item["DOI"] = specs["B"]["doi"]
            return SimpleNamespace(raise_for_status=response.raise_for_status, json=lambda: payload)
        root = ET.fromstring(response.text)
        for item in root.findall(".//item"):
            title, description = item.find("title"), item.find("description")
            if title is not None and title.text == "Active learning for molecular design":
                title.text = content("C")[0]
                if description is not None and description.text:
                    description.text = content("C")[1]
        return SimpleNamespace(raise_for_status=response.raise_for_status, text=ET.tostring(root, encoding="unicode"))
    patch.setattr(chemrxiv, "_make_session", lambda: SimpleNamespace(get=get))
    return trace


class MemoryLogger:
    def __init__(self):
        self.events = []
    def info(self, stage, event, **fields):
        self.events.append({"stage": stage, "event": event, **fields})
    warning = info
    error = info
    def timer(self, stage):
        return SimpleNamespace(finish=lambda **fields: self.info(stage, "finished", **fields))


def freeze_clock(patch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 4, 7)
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return STAMP if tz else STAMP.replace(tzinfo=None)
    patch.setattr("web.publishing.date", FixedDate)
    patch.setattr("web.publishing.datetime", FixedDatetime)
    patch.setattr("web.blog_template.date", FixedDate)
    patch.setenv("DIGEST_RUN_ID", "offline-acceptance-fixed")


def install_generation(patch, scenario, calls):
    original = scientific_summary.summarize_scientific
    def summarizer(paper):
        packet = build_section_payload(paper)["evidence"]
        def chat(prompt, **kwargs):
            calls.append({"kind": "scientific", "paper_url": paper["url"],
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "passage_ids": [p["passage_id"] for p in packet]})
            if scenario == "generation_failure":
                raise RuntimeError("Synthetic local generation failure")
            sections = scientific_summary.extractive_sections(packet)
            for entry in sections.values():
                entry["text"] = entry["text"].removeprefix("Source passage (unverified): ")
            if scenario == "unknown_citation":
                sections["methodology"] = {"text": "A molecular predictor was trained.", "passage_ids": ["FOREIGN-PAPER-PASSAGE"]}
            if scenario == "new_number":
                sections["quantitative_findings"]["text"] = "RMSE was 9999 log mol/L."
            if scenario == "reversed_comparison":
                # All values/units occur in the cited source, but their model assignment is reversed.
                import re
                source = sections["quantitative_findings"]["text"]
                match = re.search(r"from ([0-9.]+) to ([0-9.]+) log mol/L", source)
                if match:
                    sections["quantitative_findings"]["text"] = (
                        f"The graph model achieved RMSE {match[1]} and the random forest achieved RMSE {match[2]} log mol/L.")
            if scenario in {"unsafe_links", "unrelated_https_reference"}:
                extra = (' [unsafe](javascript:alert("X")) <script>INJECTED_SCRIPT</script> '
                         '[safe](https://example.invalid/approved){onclick="INJECTED_HANDLER"}'
                         if scenario == "unsafe_links" else f" See [study]({UNRELATED_URL}).")
                sections["methodology"]["text"] += extra
            return json.dumps(sections)
        return original(paper, chat=chat)
    patch.setattr(providers, "summarize_scientific", summarizer)
    def weekly(prompt, **kwargs):
        calls.append({"kind": "narrative", "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()})
        return BAD_NARRATIVE if scenario == "unsupported_narrative" else SAFE_NARRATIVE
    patch.setattr(narrative, "chat_with_model_fallbacks", weekly)
    patch.setenv("SUMMARY_PROVIDER", "ollama")


def prepare_case(folder, patch, scenario="healthy", *, include_irrelevant=True, settings=None):
    folder.mkdir(parents=True, exist_ok=True)
    patch.chdir(folder)
    freeze_hash_backend(patch)
    freeze_clock(patch)
    trace = install_fixture_transports(patch, scenario, include_irrelevant)
    documents = write_documents(folder / "fixture-pdfs")
    requests, calls = [], []
    def key_for(url):
        return "A" if "/arxiv/" in url else "B" if "pubmed" in url or scenario == "duplicate_work" and url.endswith("/0") else "C"
    def retrieve(paper):
        requests.append(paper["url"])
        missing = scenario == "insufficient_evidence" or scenario in {"abstract_only", "brief_fallback"} and "pubmed" in paper["url"]
        return {"path": None if missing else documents[key_for(paper["url"])],
                "outcome": "unavailable" if missing else "success", "route": "offline_fixture", "network_requests": 0}
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected legacy evidence path")
    dependencies = EvidenceBuilderDependencies(
        download_pdf=forbidden, extract_pdf_text=forbidden, extract_sections=forbidden,
        build_paper_context=forbidden, rank_sentences=forbidden, retrieve_full_text=retrieve)
    builder = FeaturedPaperEvidenceBuilder(dependencies, strategy="section_aware", summary_format="scientific_sections",
        fallback_policy="brief_only" if scenario == "brief_fallback" else "allow")
    settings = settings or PipelineSettings()
    retriever = make_retriever(folder / "source-cache")
    logger = MemoryLogger()
    retriever.logger = logger
    install_generation(patch, scenario, calls)
    paths = PipelinePaths()
    pipeline = ResearchDigestPipeline(retriever,
        EvidencePreparationPipeline(builder, settings.max_featured_papers, settings.max_brief_papers),
        DigestPublisher(paths), paths, settings, llm.summarize_papers,
        narrative_generator=narrative.generate_weekly_narrative, logger=logger)
    return SimpleNamespace(pipeline=pipeline, trace=trace, requests=requests, generation_calls=calls,
                           documents=documents, logger=logger)


class ParsedHTML(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links, self.ids, self.citations, self.script_data, self.handlers = [], [], [], [], []
        self.in_script = False
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.in_script = tag == "script" or self.in_script
        self.links += [attrs[key] for key in ("href", "src") if key in attrs]
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if "data-citation-status" in attrs:
            self.citations.append((attrs.get("data-passage-id"), attrs["data-citation-status"]))
        self.handlers += [value for key, value in attrs.items() if key.startswith("on")]
    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
    def handle_data(self, data):
        if self.in_script:
            self.script_data.append(data)


def artifacts(folder):
    return {str(p.relative_to(folder)).replace("\\", "/"): p.read_bytes()
            for tree in (folder / "data", folder / "docs") for p in tree.rglob("*") if p.is_file()}


def inspect_publication(folder, result):
    manifest = verify_manifest(folder / "docs/publication.json", result.run_id)
    summaries = json.loads((folder / "data/summaries.json").read_text(encoding="utf-8"))
    post = (folder / result.weekly_post).read_text(encoding="utf-8")
    parsed = ParsedHTML(post)
    identity_errors, unsupported_copy = [], []
    for paper in summaries:
        if paper.get("brief"):
            continue
        packet = {p["passage_id"]: p for p in paper["selected_evidence"]}
        for key, section in paper["scientific_sections"].items():
            cited = [packet[pid] for pid in section["passage_ids"] if pid in packet]
            if len(cited) != len(section["passage_ids"]) or any(p["paper_id"] != paper["url"] for p in cited):
                identity_errors.append((paper["url"], key))
            source = " ".join(p["text"] for p in cited)
            claim = section["text"].removeprefix("Source passage (unverified): ")
            if claim != scientific_summary.NOT_ESTABLISHED and claim not in source:
                unsupported_copy.append((paper["url"], key))
    return {"manifest_health_equal": manifest["metadata"]["retrieval"] == result.retrieval,
        "summary_count": len(summaries), "citation_count": len(parsed.citations),
        "unresolved_citations": [item for item in parsed.citations if item[1] != "resolved"],
        "wrong_paper_citations": identity_errors, "not_verbatim_fixture_sections": unsupported_copy,
        "unsafe_link_schemes": [link for link in parsed.links if urlsplit(link).scheme.lower() not in {"", "http", "https", "mailto"}],
        "duplicate_html_ids": sorted({ident for ident in parsed.ids if parsed.ids.count(ident) > 1}),
        "summaries": summaries, "parsed": parsed, "post": post}

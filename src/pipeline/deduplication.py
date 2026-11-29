from digest_core.utils import load_json, save_json
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


ARCHIVE_FILE = "data/paper_archive.json"
IDENTITY_FIELDS = ("doi", "doi_identity", "source_records")
_SOURCE_FIELDS = ("source", "url", "doi", "DOI", "retrieval_route", "preprint_id",
                  "version", "version_id", "source_identifier")


def normalize_doi(value: object) -> str | None:
    """Normalize an explicit DOI only; never infer one from an article URL/title."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.lower().startswith("doi:"):
        value = value[4:].strip()
    if value.lower().startswith(("https://", "http://")):
        try:
            parsed = urlsplit(value)
            if parsed.netloc.lower() not in {"doi.org", "dx.doi.org"} or parsed.query or parsed.fragment:
                return None
            value = parsed.path.lstrip("/")
        except ValueError:
            return None
    value = unquote(value)
    return value.casefold() if value.isprintable() and re.fullmatch(r"10\.\d{4,9}/[^\s<>]+", value) else None


def deduplicate_papers(papers: list[dict]) -> list[dict]:
    """Keep first eligible DOI/URL identity and all explicit provider aliases.

    No title similarity or inferred version equivalence. Inputs are not mutated.
    Conflicting explicit versions sharing one DOI require review, not a merge.
    """
    result: list[dict] = []
    grouped: dict[tuple[str, str], dict] = {}
    for paper in papers:
        doi = normalize_doi(paper.get("doi")) or normalize_doi(paper.get("DOI"))
        identity = ("doi", doi) if doi else ("url", paper.get("url"))
        if not identity[1]:
            result.append(dict(paper))
            continue
        aliases = [{key: item[key] for key in _SOURCE_FIELDS if key in item}
                   for item in (paper.get("source_records") or []) if isinstance(item, dict)]
        if not any(item.get("url") == paper.get("url") for item in aliases):
            aliases.insert(0, {key: paper[key] for key in _SOURCE_FIELDS if key in paper})
        target = grouped.get(identity)
        if target is None:
            target = dict(paper)
            if doi:
                target.update(doi=doi, doi_identity=doi)
            target["source_records"] = []
            grouped[identity] = target
            result.append(target)
        combined = target["source_records"] + aliases
        if doi:
            for field in ("version", "version_id"):
                versions = {str(item[field]).strip() for item in combined if item.get(field) is not None and str(item[field]).strip()}
                if len(versions) > 1:
                    raise ValueError("Conflicting explicit versions for one DOI; publication requires review")
        for alias in aliases:
            if alias not in target["source_records"]:
                target["source_records"].append(alias)
    return result


def load_archive():
    archive = load_json(ARCHIVE_FILE, default={})
    return archive if isinstance(archive, dict) else {}


def save_archive(archive):
    save_json(archive, ARCHIVE_FILE)


def split_new_and_seen_papers(papers):
    archive = load_archive()
    new_papers = []
    seen_papers = []

    for paper in papers:
        url = paper.get("url")
        if not url:
            continue

        if url not in archive:
            new_papers.append(paper)
        else:
            seen_papers.append(paper)

    return new_papers, seen_papers


def archive_with_seen(papers):
    """Prepare state without writing; never overwrite unreadable prior history."""
    path = Path(ARCHIVE_FILE)
    archive = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(archive, dict):
        raise ValueError("Seen-paper history must be a JSON object")

    for paper in papers:
        urls = [paper.get("url"), *(item.get("url") for item in (paper.get("source_records") or []) if isinstance(item, dict))]
        for url in urls:
            if url:
                archive[url] = True

    return archive


def mark_papers_seen(papers):
    save_archive(archive_with_seen(papers))


def filter_new_papers(papers):
    new_papers, _ = split_new_and_seen_papers(papers)
    mark_papers_seen(new_papers)
    return new_papers

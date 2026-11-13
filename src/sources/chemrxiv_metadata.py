"""Additive ChemRxiv metadata, independent of scientific eligibility gates."""
from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from collections.abc import Mapping

from sources.acquisition import AcquisitionObservation, diagnostic_count


METADATA_VERSION = "chemrxiv-metadata-provenance-v1"
QUALITY_REASONS = ("missing_doi", "malformed_doi", "missing_abstract", "title_fallback")


class _Text(HTMLParser):
    # Inline markup must not turn H<sub>2</sub>O into H 2 O. Retain text,
    # including mathematical comparisons, without emitting tags or attributes.
    BLOCKS = {
        "p", "div", "br", "hr", "li", "ul", "ol", "section", "article",
        "aside", "header", "footer", "main", "address", "blockquote", "pre",
        "dl", "dt", "dd", "figure", "figcaption", "table", "caption",
        "thead", "tbody", "tfoot", "tr", "th", "td",
        "h1", "h2", "h3", "h4", "h5", "h6",
        "abstract", "jats:p", "jats:abstract", "jats:sec", "jats:title",
        "jats:table", "jats:tr", "jats:th", "jats:td",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCKS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.BLOCKS:
            self.parts.append(" ")

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(value: str) -> str:
    """Convert provider markup to inert text; never interpret code or URLs.

    Decode entities once via HTMLParser. Already escaped literal angle brackets
    stay literal text, rather than being reparsed as markup.
    """
    parser = _Text()
    parser.feed(value)
    parser.close()
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()


def _explicit(value: object) -> str | None:
    # Identifier metadata is never reconstructed from titles, dates or URL paths.
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def record_metadata(item: Mapping, route: str, abstract_missing: bool) -> dict:
    result = {"retrieval_route": route, "abstract_missing": abstract_missing,
              "abstract_source": "title_fallback" if abstract_missing else "provider"}
    doi = item.get("DOI") or item.get("doi") or item.get("prism_doi")
    if doi is None:
        # An explicitly supplied DOI in a GUID/DC identifier is still a DOI.
        # Arbitrary article URLs and opaque IDs are never reverse-engineered.
        for key in ("dc_identifier", "id", "guid"):
            candidate = _explicit(item.get(key))
            if candidate and re.match(r"^(?:10\.\d{4,9}/|doi:|https?://(?:dx\.)?doi\.org/)", candidate, re.I):
                doi = candidate
                break
    if doi is not None:
        value = _explicit(doi)
        if value:
            value = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", value, flags=re.I)
        if value and re.fullmatch(r"10\.\d{4,9}/[^\s<>]+", value):
            result["doi"] = value
        else:
            result["doi_status"] = "malformed"
    else:
        result["doi_status"] = "missing"
    for key in ("preprint_id", "version", "version_id"):
        if (value := _explicit(item.get(key))) is not None:
            result[key] = value
    # RSS GUID/Atom ID is a provider identifier, not necessarily a preprint ID.
    for key in ("id", "guid", "dc_identifier"):
        if (value := _explicit(item.get(key))) is not None:
            result["source_identifier"] = value
            break
    return result


@dataclass
class ChemRxivObservation(AcquisitionObservation):
    metadata_quality: dict[str, int] = field(default_factory=dict)

    def note(self, metadata: dict) -> None:
        reasons = []
        if metadata.get("doi_status") in ("missing", "malformed"):
            reasons.append(f"{metadata['doi_status']}_doi")
        if metadata.get("abstract_missing"):
            reasons.extend(("missing_abstract", "title_fallback"))
        for reason in reasons:
            self.metadata_quality[reason] = self.metadata_quality.get(reason, 0) + 1

    def to_dict(self) -> dict:
        result = super().to_dict()
        result["metadata_quality"] = {
            key: count for key in QUALITY_REASONS
            if (count := diagnostic_count(self.metadata_quality.get(key))) is not None and count > 0
        }
        total, returned, limit = (result[key] for key in
                                  ("provider_total", "search_returned_records", "record_limit"))
        # Retain existing coverage_status semantics; distinguish a known shortfall
        # from a possible cap truncation when the provider total is unavailable.
        result["potential_truncation"] = (
            total > returned if total is not None and returned is not None else
            returned >= limit if returned is not None and limit is not None else None
        )
        return result

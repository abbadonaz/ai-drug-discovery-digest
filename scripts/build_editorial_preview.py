"""Create an isolated, synthetic preview using the production publication pipeline."""
import argparse
from pathlib import Path
import sys

from pytest import MonkeyPatch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from digest_acceptance_support import prepare_case, inspect_publication
from digest_core.models import PipelineSettings
from triage.interest_profile import load_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    folder = args.destination.resolve()
    if folder.exists():
        raise SystemExit("Preview destination must not exist")
    with MonkeyPatch.context() as patch:
        case = prepare_case(folder, patch, settings=PipelineSettings(max_featured_papers=5, max_brief_papers=15))
        case.pipeline.interest_profile = load_profile(ROOT / "config/research_interests.json")
        result = case.pipeline.run()
        if result.status != "published":
            raise RuntimeError("Synthetic preview publication failed")
        audit = inspect_publication(folder, result)
        if audit["unresolved_citations"] or audit["wrong_paper_citations"]:
            raise RuntimeError("Preview citation integrity failed")
    print(folder / "docs")


if __name__ == "__main__":
    main()

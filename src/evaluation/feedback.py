"""Local relevance judgments; no automatic profile mutation."""
import argparse
import json
from pathlib import Path

from digest_core.atomic import atomic_write_text, publication_lock
from evaluation.personalized import ranking_metrics


def load_labels(path):
    path = Path(path)
    if not path.exists():
        return {}
    labels = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(labels, dict) or any(not isinstance(key, str) or type(value) is not int or not 0 <= value <= 3 for key, value in labels.items()):
        raise ValueError("Feedback must map URLs to integer grades 0–3")
    return labels


def record_label(path, url, grade):
    if not isinstance(url, str) or not url.startswith(("https://", "http://")) or type(grade) is not int or not 0 <= grade <= 3:
        raise ValueError("Expected a paper URL and grade 0–3")
    path = Path(path)
    with publication_lock(path.with_suffix(path.suffix + ".lock")):
        labels = load_labels(path)
        labels[url] = grade
        atomic_write_text(path, json.dumps(labels, indent=2, sort_keys=True) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", default="data/local_feedback.json")
    sub = parser.add_subparsers(dest="command", required=True)
    label = sub.add_parser("label")
    label.add_argument("url")
    label.add_argument("grade", type=int, choices=range(4))
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("ranked", type=Path)
    evaluate.add_argument("--k", type=int, default=10)
    args = parser.parse_args()
    if args.command == "label":
        record_label(args.labels, args.url, args.grade)
    else:
        papers = json.loads(args.ranked.read_text(encoding="utf-8"))
        print(json.dumps(ranking_metrics([p["url"] for p in papers], load_labels(args.labels), args.k), indent=2))


if __name__ == "__main__":
    main()

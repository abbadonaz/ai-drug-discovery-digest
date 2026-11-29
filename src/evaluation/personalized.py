"""Offline evaluation of graded relevance labels keyed by paper URL."""
import math


def ranking_metrics(ranked_urls, labels, k=10):
    if k < 1 or any(not isinstance(v, int) or not 0 <= v <= 3 for v in labels.values()):
        raise ValueError("Expected positive k and integer relevance labels from 0 to 3")
    ranked = list(dict.fromkeys(ranked_urls))[:k]
    relevant = {url for url, grade in labels.items() if grade >= 2}
    hits = len(relevant.intersection(ranked))
    def dcg(grades):
        return sum((2 ** grade - 1) / math.log2(i + 2) for i, grade in enumerate(grades))
    ideal = dcg(sorted(labels.values(), reverse=True)[:k])
    return {"precision_at_k": hits / k, "recall_at_k": hits / len(relevant) if relevant else None,
            "ndcg_at_k": dcg([labels.get(url, 0) for url in ranked]) / ideal if ideal else None,
            "judged_at_k": sum(url in labels for url in ranked) / k}

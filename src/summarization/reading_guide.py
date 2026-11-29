"""Editorial questions, not claims about a paper or its scientific validity."""

QUESTIONS = {
    "Uncertainty & calibration": "Check empirical coverage, interval width, and calibration under chemical distribution shift.",
    "Active learning & DMTA": "Compare acquisition strategies at equal experimental budgets and with repeated initializations.",
    "Generative design & MPO": "Check objective trade-offs, novelty, synthetic feasibility, and experimentally confirmed outcomes.",
    "Molecular ML & representations": "Inspect data leakage, scaffold or temporal splits, baseline strength, and low-data performance.",
    "QSAR, ADMET & SAR": "Check assay comparability, applicability domains, endpoint definitions, and external validation.",
    "DEL & screening informatics": "Inspect count normalization, controls, replicate agreement, enrichment uncertainty, and off-DNA hit confirmation.",
    "Hit-to-lead & medicinal chemistry": "Check chemical-series coverage, experimental SAR, selectivity and synthetic constraints.",
    "Structure-based modeling": "Check target and ligand leakage, pose or affinity metrics, and prospective experimental confirmation.",
    "Statistical modeling & safety": "Check likelihood assumptions, censoring, uncertainty intervals, and independent evaluation.",
    "Emerging discovery technologies": "Check whether the reported evidence establishes a measurable discovery advantage over conventional methods.",
}


def reading_questions(tags):
    return [QUESTIONS[tag] for tag in dict.fromkeys(tags) if tag in QUESTIONS][:3]

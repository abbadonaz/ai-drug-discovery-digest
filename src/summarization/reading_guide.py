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
    aliases = {"Uncertainty Quantification": "Uncertainty & calibration",
               "Bayesian Optimization & Active Learning": "Active learning & DMTA",
               "Molecular Representation Learning": "Molecular ML & representations",
               "Generative Chemistry & Molecular Design": "Generative design & MPO",
               "QSAR & ADMET": "QSAR, ADMET & SAR",
               "Structure-Based Modeling & Docking": "Structure-based modeling",
               "Drug Discovery & Cheminformatics": "Hit-to-lead & medicinal chemistry"}
    selected = [QUESTIONS[aliases.get(tag, tag)] for tag in dict.fromkeys(tags) if aliases.get(tag, tag) in QUESTIONS]
    return (selected + ["Assess whether the method can generalize across chemical series, targets or datasets; distinguish demonstrated transfer from prospective workflow integration."])[:3] if selected else []

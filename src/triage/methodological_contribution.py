"""Conservative title/abstract contribution triage, not verified novelty.

Only public bibliographic text is consumed. No user or conversation context,
private profile data, or external model call is used.
"""
import re

METHODS = re.compile(r"\b(?:framework|architecture|algorithm|encoder|representation|embedding|pretrain(?:ed|ing)?|self-supervised|jepa|foundation model|acquisition function|calibration|conformal prediction|uncertainty estimation|optimization strateg(?:y|ies)|benchmark|evaluation protocol|learning method|predictive model)\b", re.I)
INTRODUCES = re.compile(r"\b(?:we (?:introduce|propose|present|develop|design)|(?:novel|new) (?:framework|architecture|algorithm|encoder|representation|embedding|method|benchmark|acquisition function)|introduc(?:e|es|ing) (?:a|an|the))\b", re.I)
BENCHMARK = re.compile(r"\b(?:benchmark(?:ing|s)?|systematic (?:comparison|evaluation)|comparative evaluation|ablation|data leakage|scaffold split|temporal split|out-of-distribution|distribution shift|generalization)\b", re.I)
GENERAL = re.compile(r"\b(?:across (?:multiple |diverse |different )?(?:tasks|datasets|targets|chemical series|benchmarks)|multiple (?:datasets|tasks|targets)|transfer learning|generaliz\w*|general-purpose|task-agnostic|pretrain\w*|foundation model|molecular representation|self-supervised|jepa|cross-domain)\b", re.I)
APPLICATION = re.compile(r"\b(?:we (?:applied|used|employed|utilized)|identif\w* (?:potential |novel )?(?:inhibitors|ligands|candidates)|virtual screening (?:of|against)|inhibitors of|treatment of|network pharmacology|molecular docking and molecular dynamics|repurposing|therapeutic candidates)\b", re.I)


def assess_contribution(paper):
    title = str(paper.get("title", ""))
    abstract = str(paper.get("abstract", ""))
    text = title + " " + abstract
    method = bool(METHODS.search(text))
    introduction = bool(INTRODUCES.search(text))
    benchmark = bool(BENCHMARK.search(text))
    general = bool(GENERAL.search(text))
    application = bool(APPLICATION.search(text))
    # A benchmark word in an application paper does not establish a benchmark contribution.
    if method and introduction and (general or not application):
        kind, methodology = "method_development", .9
    elif benchmark and (general or BENCHMARK.search(title)) and not (application and not general):
        kind, methodology = "method_evaluation", .8
    elif method and general and not application:
        kind, methodology = "method_candidate", .65
    elif application:
        kind, methodology = "routine_application", .15
    else:
        kind, methodology = "uncertain", .25
    transferability = .85 if general and method else .45 if method and not application else .15
    signals = [name for name, present in (("method_terms", method), ("introduction_language", introduction),
                ("evaluation_terms", benchmark), ("generalization_terms", general), ("application_terms", application)) if present]
    return {"contribution_type": kind, "methodological_score": methodology,
            "transferability_score": transferability, "contribution_signals": signals}

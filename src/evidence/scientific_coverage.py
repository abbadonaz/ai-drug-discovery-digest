"""Conservative lexical coverage signals, not claim verification or entailment.

Roles describe information in an eligible passage, independently of imperfect
PDF headings. An absent signal means undetected, never proof of inapplicability.
"""
import re

from evidence.scientific_sections import METHOD_CATEGORIES


SCIENTIFIC_CATEGORIES = ("objective", "predictor", "acquisition", "evaluation", "results", "limitations")
SCIENTIFIC_DETAILS = ("method_overview", "benchmark_protocol", "benchmark_qualification", "statistical_protocol", "model_construction")


def scientific_roles(passage: dict) -> set[str]:
    """Recognize explicit scientific content without changing source text or IDs."""
    text = passage["text"]
    section = passage["section"]
    # Join PDF word breaks only for matching; the evidence remains verbatim.
    normalized = re.sub(r"(?<=[a-z])-\s*(?=[a-z])", "", text.lower())

    def has(pattern: str) -> bool:
        return bool(re.search(pattern, normalized))

    roles: set[str] = set()
    study_action = has(r"\b(?:we (?:propose|present|develop|introduce|investigate|aim)|"
                       r"(?:this|our) (?:study|work|paper|method|framework)\b)")
    objective = has(r"\b(?:difficult|challenge|problem|aim|objective|goal|investigat\w*|"
                    r"to (?:discover|predict|identify|address|screen|find))\b")
    if (study_action and objective) or has(r"\b(?:discovery|research) objective\b"):
        roles.add("objective")
    mechanism = has(r"\b(?:three[ -]?stage predictor|role[ -]?conditioned interactions|"
                    r"anchored temperature response|message passing|"
                    r"(?:graph|gine|shared) (?:neural )?(?:encoder|network)|"
                    r"derivative[ -]?based physics loss|physics residual.{0,60}(?:compares|measures)|"
                    r"architecture\b.{0,80}(?:composed of|consists of|comprises)|"
                    r"(?:model|predictor|framework)\b.{0,60}(?:combines|couples)\b)")
    if mechanism:
        roles.add("predictor")
    # Mentioning acquisition or an ablation name alone does not define a rule.
    acquisition = has(r"\b(?:acquisition|prc[ -]?ucb|exploration margin)\b")
    defines_rule = has(r"\b(?:combines?|adds?|fits?|fitted|calibrates?|calibrated (?:to|using|against)|selects?)\b")
    rule_inputs = has(r"\b(?:predicted utility|ensemble disagreement|physics residual|"
                      r"signed errors|acquisition score)\b")
    if acquisition and defines_rule and rule_inputs:
        roles.add("acquisition")
    if mechanism and has(r"\b(?:combines?|couples?|decomposes?|consists of|composed of|comprises)\b"):
        roles.add("method_overview")

    construction = has(r"\b(?:out[ -]?of[ -]?fold|oof|inner validation|bootstrap)\b")
    if construction:
        roles.add("model_construction")
    benchmark = has(r"\b(?:locked set|scaffold|temporal split|"
                    r"test set|train[ -]test|held[ -]out (?:test|data)|"
                    r"held[ -]?out.{0,50}(?:evaluation|test)|"
                    r"evaluat\w*.{0,60}molecules generated for each|"
                    r"discovery pool|initialization.{0,100}seeds?)\b")
    benchmark = benchmark and (section in METHOD_CATEGORIES or has(
        r"\b(?:assigned|uses?|used|evaluat\w*|drawn|initialized|initialization|trained|generated)\b"))
    external = has(r"\bexternal validation\b") and not has(
        r"\b(?:no|without)\s+(?:\w+\s+){0,2}external validation\b")
    benchmark = benchmark or external
    statistics = has(r"\b(?:sign test|wilcoxon|holm[ -]?adjusted|"
                     r"paired (?:tests|comparisons).{0,80}(?:task|seed))\b")
    # Internal validation/OOF construction alone cannot establish benchmark coverage.
    if benchmark and (not construction or has(r"\b(?:locked set|test set|discovery pool)\b")):
        roles.update(("evaluation", "benchmark_protocol"))
    if statistics:
        roles.update(("evaluation", "statistical_protocol"))
    if has(r"\b(?:excluded|omitted|disabled|not used)\b.{0,50}\b(?:benchmark|evaluation)\b"):
        roles.update(("evaluation", "benchmark_qualification"))
    if section in {"results", "results_discussion"} and has(
        r"\b(?:achiev\w*|ranks?|wins?|sav\w*|outperform\w*|not statistically significant)\b"
    ) and re.search(r"\d", text):
        roles.add("results")
    if has(r"\b(?:limitations?\b.{0,100}(?:remain|first|current|include)|"
           r"not (?:been )?evaluated|no external validation|no experimental|"
           r"not measured|not accounted for|only varying condition|room for improvement)\b"):
        roles.add("limitations")
    return roles

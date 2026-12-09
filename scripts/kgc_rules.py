"""Deterministic KGC, alias canonicalization, ATC parsing, and food extraction rules.

Addresses all Phase 1 raw dataset findings prior to Relate graph ingestion:
1. Canonical drug aliases (e.g., aspirin -> acetylsalicylic acid, rifampin -> rifampicin)
2. 100% coverage regex KGC across all 86 templates in db_drug_interactions.csv
3. Generic Template #1 isolation (counted for CQ1/CQ3 degree, excluded from CQ2 convergence)
4. Space-concatenated ATC Level-4 parser preserving acronyms while dropping combo noise
5. Actionable FoodOrSupplement entity extraction filtering out routine dosing notes
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# 1. Drug Name Normalization & Aliases
# ---------------------------------------------------------------------------

CANONICAL_DRUG_ALIASES: dict[str, str] = {
    "aspirin": "acetylsalicylic acid",
    "asa": "acetylsalicylic acid",
    "paracetamol": "acetaminophen",
    "acetaminophen (paracetamol)": "acetaminophen",
    "rifampin": "rifampicin",
    "sodium valproate": "valproic acid",
    "valproate": "valproic acid",
    "dabigatran": "dabigatran etexilate",
    "ursodiol": "ursodeoxycholic acid",
    "penicillin vk": "phenoxymethylpenicillin",
    "glycopyrrolate": "glycopyrronium",
    "lithium": "lithium carbonate",
    "iron sulfate": "ferrous sulfate",
    "sennosides": "senna",
    "albuterol": "salbutamol",
    "adrenaline": "epinephrine",
    "noradrenaline": "norepinephrine",
    "furosemide (lasix)": "furosemide",
    "warfarin sodium": "warfarin",
}


def normalize_name(name: str | None) -> str:
    """Lowercase and collapse whitespace for deterministic drug matching."""
    if not name:
        return ""
    return re.sub(r"\s+", " ", name.strip().lower())


def resolve_drug_alias(name: str | None) -> str:
    """Normalize a drug name and map common clinical synonyms to DrugBank canonical names."""
    norm = normalize_name(name)
    return CANONICAL_DRUG_ALIASES.get(norm, norm)


# ---------------------------------------------------------------------------
# 2. Interaction Description KGC (100% Coverage Across All 86 Templates)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DDIExtraction:
    mechanism: str
    adverse_effects: tuple[str, ...]
    is_generic_flag: bool


# Ordered specific-to-general patterns covering every observed DrugBank template.
# Each entry: (compiled_regex, mechanism, adverse_effects_tuple, is_generic_flag)
_ACTIVITY_EFFECT_MAP: dict[str, str] = {
    "hypotensive": "Hypotension",
    "orthostatic hypotensive": "Orthostatic Hypotension",
    "hypertensive": "Hypertension",
    "antihypertensive": "Loss of Antihypertensive Efficacy",
    "qtc-prolonging": "QTc Prolongation",
    "central nervous system depressant (cns depressant)": "CNS Depression",
    "central nervous system depressant (cns depressant) and hypertensive": "CNS Depression",
    "hypotensive and central nervous system depressant (cns depressant)": "Hypotension",
    "anticoagulant": "Bleeding / Anticoagulation",
    "antiplatelet": "Bleeding / Anticoagulation",
    "hypoglycemic": "Hypoglycemia",
    "hyperglycemic": "Hyperglycemia",
    "bradycardic": "Bradycardia",
    "tachycardic": "Tachycardia",
    "hypokalemic": "Hypokalemia",
    "hyperkalemic": "Hyperkalemia",
    "hyponatremic": "Hyponatremia",
    "hypocalcemic": "Hypocalcemia",
    "hypercalcemic": "Hypercalcemia",
    "cardiotoxic": "Cardiotoxicity",
    "arrhythmogenic": "Arrhythmia",
    "atrioventricular blocking (av block)": "AV Block",
    "sedative": "Sedation",
    "neuroexcitatory": "Neuroexcitotoxicity",
    "neurotoxic": "Neurotoxicity",
    "central neurotoxic": "Neurotoxicity",
    "serotonergic": "Serotonin Toxicity",
    "nephrotoxic": "Nephrotoxicity",
    "hepatotoxic": "Hepatotoxicity",
    "ototoxic": "Ototoxicity",
    "myopathic rhabdomyolysis": "Myopathy / Rhabdomyolysis",
    "neuromuscular blocking": "Neuromuscular Blockade",
    "adverse neuromuscular": "Neuromuscular Toxicity",
    "respiratory depressant": "Respiratory Depression",
    "fluid retaining": "Fluid Retention",
    "bronchodilatory": "Bronchodilation Alteration",
    "bronchoconstrictory": "Bronchoconstriction",
    "diuretic": "Diuretic Efficacy Alteration",
    "anticholinergic": "Anticholinergic Toxicity",
    "immunosuppressive": "Immunosuppression",
    "vasoconstricting": "Vasoconstriction",
    "vasodilatory": "Vasodilation",
    "vasopressor": "Vasopressor Effect",
    "analgesic": "Analgesic Alteration",
    "constipating": "Constipation",
    "thrombogenic": "Thrombosis Risk",
    "antipsychotic": "Antipsychotic Toxicity",
    "stimulatory": "CNS Stimulation",
    "ulcerogenic": "GI Ulceration / Bleeding",
    "myelosuppressive": "Myelosuppression",
    "photosensitizing": "Photosensitivity",
    "dermatologic adverse": "Dermatologic Toxicity",
}

_ACTIVITY_MULTI_EFFECTS: dict[str, tuple[str, ...]] = {
    "central nervous system depressant (cns depressant) and hypertensive": (
        "CNS Depression",
        "Hypertension",
    ),
    "hypotensive and central nervous system depressant (cns depressant)": (
        "Hypotension",
        "CNS Depression",
    ),
}

_RE_GENERIC = re.compile(
    r"^The risk or severity of adverse effects can be increased when .+ is combined with .+\.$",
    re.IGNORECASE,
)
_RE_RISK_SPECIFIC = re.compile(
    r"^The risk (?:or severity )?of (?P<effect>.+?) (?:to .+ )?(?:can be|is) increased when .+ is combined with .+\.$",
    re.IGNORECASE,
)
_RE_METABOLISM = re.compile(
    r"^The metabolism of .+ can be (?P<dir>increased|decreased) when combined with .+\.$",
    re.IGNORECASE,
)
_RE_SERUM_CONC = re.compile(
    r"^The serum concentration of (?:the active metabolites of )?.+ can be (?P<dir>increased|decreased|reduced) when .+?(?:resulting in a loss in efficacy)?\.$",
    re.IGNORECASE,
)
_RE_EXCRETION = re.compile(
    r"^.+ may (?P<dir>increase|decrease) the excretion rate of .+?(?P<res>which could result in .+)?\.$",
    re.IGNORECASE,
)
_RE_ABSORPTION = re.compile(
    r"(?:can cause (?:an increase|a decrease) in the absorption|The absorption of .+ can be (?P<dir>increased|decreased))",
    re.IGNORECASE,
)
_RE_BIOAVAIL = re.compile(
    r"^The bioavailability of .+ can be (?P<dir>increased|decreased) when combined with .+\.$",
    re.IGNORECASE,
)
_RE_PROTEIN_BIND = re.compile(
    r"^The protein binding of .+ can be (?P<dir>increased|decreased) when combined with .+\.$",
    re.IGNORECASE,
)
_RE_EFFICACY = re.compile(
    r"^The therapeutic efficacy of .+ can be (?P<dir>increased|decreased) when used in combination with .+\.$",
    re.IGNORECASE,
)
_RE_DIAGNOSTIC = re.compile(
    r"^.+ may decrease effectiveness of .+ as a diagnostic agent\.$",
    re.IGNORECASE,
)
_RE_ACTIVITY = re.compile(
    r"^.+ may (?P<dir>increase|decrease) the (?P<act>.+?) activities of .+\.$",
    re.IGNORECASE,
)

_RISK_EFFECT_NORMALIZATION: dict[str, str] = {
    "qtc prolongation": "QTc Prolongation",
    "bleeding": "Bleeding / Anticoagulation",
    "hypotension": "Hypotension",
    "heart failure": "Heart Failure",
    "hypertension": "Hypertension",
    "a hypersensitivity reaction": "Hypersensitivity Reaction",
    "hyperkalemia": "Hyperkalemia",
}


def extract_ddi_kgc(description: str) -> DDIExtraction:
    """Extract deterministic Mechanism and AdverseEffect(s) from a DDI description."""
    desc = re.sub(r"\s+", " ", description.strip())

    if _RE_GENERIC.match(desc):
        return DDIExtraction(
            mechanism="Increased Adverse Effect Risk (Unspecified)",
            adverse_effects=(),
            is_generic_flag=True,
        )

    if m := _RE_RISK_SPECIFIC.match(desc):
        raw_eff = m.group("effect").strip().lower()
        eff = _RISK_EFFECT_NORMALIZATION.get(raw_eff, raw_eff.title())
        return DDIExtraction(
            mechanism="Pharmacodynamic Synergism",
            adverse_effects=(eff,),
            is_generic_flag=False,
        )

    if m := _RE_METABOLISM.match(desc):
        direction = m.group("dir").lower()
        mech = "Decreased Metabolism" if direction == "decreased" else "Increased Metabolism"
        effs = ("Drug Accumulation / Toxicity Risk",) if direction == "decreased" else ("Reduced Therapeutic Efficacy",)
        return DDIExtraction(mechanism=mech, adverse_effects=effs, is_generic_flag=False)

    if m := _RE_SERUM_CONC.match(desc):
        direction = m.group("dir").lower()
        if "active metabolites" in desc.lower():
            if direction == "increased":
                return DDIExtraction(
                    mechanism="Increased Active Metabolite Concentration",
                    adverse_effects=("Drug Accumulation / Toxicity Risk",),
                    is_generic_flag=False,
                )
            return DDIExtraction(
                mechanism="Decreased Active Metabolite Concentration",
                adverse_effects=("Reduced Therapeutic Efficacy",),
                is_generic_flag=False,
            )
        if direction == "increased":
            return DDIExtraction(
                mechanism="Increased Serum Concentration",
                adverse_effects=("Drug Accumulation / Toxicity Risk",),
                is_generic_flag=False,
            )
        return DDIExtraction(
            mechanism="Decreased Serum Concentration",
            adverse_effects=("Reduced Therapeutic Efficacy",),
            is_generic_flag=False,
        )

    if m := _RE_EXCRETION.match(desc):
        direction = m.group("dir").lower()
        if direction == "decrease":
            return DDIExtraction(
                mechanism="Decreased Excretion Rate",
                adverse_effects=("Drug Accumulation / Toxicity Risk",),
                is_generic_flag=False,
            )
        return DDIExtraction(
            mechanism="Increased Excretion Rate",
            adverse_effects=("Reduced Therapeutic Efficacy",),
            is_generic_flag=False,
        )

    if _RE_ABSORPTION.search(desc):
        if "increase" in desc.lower():
            return DDIExtraction(
                mechanism="Increased Absorption",
                adverse_effects=("Drug Accumulation / Toxicity Risk",),
                is_generic_flag=False,
            )
        return DDIExtraction(
            mechanism="Decreased Absorption",
            adverse_effects=("Reduced Therapeutic Efficacy",),
            is_generic_flag=False,
        )

    if m := _RE_BIOAVAIL.match(desc):
        direction = m.group("dir").lower()
        if direction == "increased":
            return DDIExtraction(
                mechanism="Increased Bioavailability",
                adverse_effects=("Drug Accumulation / Toxicity Risk",),
                is_generic_flag=False,
            )
        return DDIExtraction(
            mechanism="Decreased Bioavailability",
            adverse_effects=("Reduced Therapeutic Efficacy",),
            is_generic_flag=False,
        )

    if _RE_PROTEIN_BIND.match(desc):
        return DDIExtraction(
            mechanism="Decreased Protein Binding",
            adverse_effects=("Altered Free Drug Concentration",),
            is_generic_flag=False,
        )

    if m := _RE_EFFICACY.match(desc):
        direction = m.group("dir").lower()
        if direction == "decreased":
            return DDIExtraction(
                mechanism="Decreased Therapeutic Efficacy",
                adverse_effects=("Reduced Therapeutic Efficacy",),
                is_generic_flag=False,
            )
        return DDIExtraction(
            mechanism="Increased Therapeutic Efficacy",
            adverse_effects=("Potentiated Pharmacologic Effect",),
            is_generic_flag=False,
        )

    if _RE_DIAGNOSTIC.match(desc):
        return DDIExtraction(
            mechanism="Decreased Therapeutic Efficacy",
            adverse_effects=("Reduced Diagnostic Efficacy",),
            is_generic_flag=False,
        )

    if m := _RE_ACTIVITY.match(desc):
        direction = m.group("dir").lower()
        act = m.group("act").strip().lower()
        if direction == "increase":
            effs = _ACTIVITY_MULTI_EFFECTS.get(act)
            if not effs:
                eff = _ACTIVITY_EFFECT_MAP.get(act, act.title())
                effs = (eff,)
            return DDIExtraction(
                mechanism="Pharmacodynamic Synergism",
                adverse_effects=effs,
                is_generic_flag=False,
            )
        # Decreased activity -> Pharmacodynamic Antagonism (except when decreasing toxicity like cardiotoxic)
        if act in {"cardiotoxic", "sedative", "stimulatory", "neuromuscular blocking", "vasoconstricting"}:
            return DDIExtraction(
                mechanism="Pharmacodynamic Antagonism",
                adverse_effects=(f"Attenuated {act.title()} Effect",),
                is_generic_flag=False,
            )
        eff = _ACTIVITY_EFFECT_MAP.get(act, act.title())
        if not eff.startswith("Loss of"):
            eff = f"Reduced {eff} Efficacy"
        return DDIExtraction(
            mechanism="Pharmacodynamic Antagonism",
            adverse_effects=(eff,),
            is_generic_flag=False,
        )

    raise ValueError(f"Unmatched DDI description template: {desc}")


# ---------------------------------------------------------------------------
# 3. ATC Level-4 TherapeuticCategory Parser
# ---------------------------------------------------------------------------

_KEEP_UPPER_IN_LEVEL4 = {
    "HMG", "ACE", "MAO", "SSRI", "SNRI", "NSAID", "COX", "PDE", "TNF",
    "VEGF", "EGFR", "JAK", "BTK", "PARP", "CDK", "MTOR", "SGLT2", "GLP",
    "GABA", "HIV", "DNA", "RNA", "ATP", "CNS", "I", "II", "III", "IV",
    "K", "A", "B", "C", "D", "E", "B1", "B2", "B6", "B12", "D2", "D3",
    "5-HT", "5-HT3", "NK1", "H1", "H2",
}

_PROPER_MID_PHRASE = {
    "Helicobacter", "Parkinson", "Alzheimer", "Cushing", "Crohn",
    "CoA", "John", "St.", "Hodgkin", "Kaposi", "Gram",
}

_LOWER_CONNECTORS = {
    "of", "for", "in", "with", "and", "or", "to", "as", "by",
    "class", "type", "group", "factor", "anti", "alpha", "beta",
    "gamma", "vitamin", "helicobacter",
}

_ATC_COMBO_NOISE = (
    "combination",
    "combinations",
    "eradication",
    "with other drugs",
    "and thiazides",
    "and diuretics",
    "and other diuretics",
    "and calcium channel blockers",
    "and potassium",
    "with corticosteroids",
    "with psycholeptics",
    "with non-opioid",
)


def _is_allcaps_heading_word(tok: str) -> bool:
    core = tok.strip(",.;:()")
    if not core or core in _KEEP_UPPER_IN_LEVEL4 or core.startswith("(") or "DPP-4" in core:
        return False
    letters = [c for c in core if c.isalpha()]
    return len(letters) >= 3 and all(c.isupper() for c in letters)


def parse_atc_level4(atc_str: str | None) -> list[str]:
    """Extract single-agent Level-4 pharmacological classes from concatenated ATC text."""
    if not atc_str or not atc_str.strip():
        return []

    tokens = atc_str.strip().split()
    chunks: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if _is_allcaps_heading_word(tok):
            if cur:
                chunks.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        chunks.append(cur)

    phrases: list[str] = []
    for ch in chunks:
        sub: list[str] = []
        for tok in ch:
            if sub:
                prev = sub[-1]
                prev_clean = prev.rstrip(",;:")
                tok_core = tok.strip("(),")
                is_new_cap = bool(
                    re.match(r"^([A-Z][a-z]{2,}|HMG|ACE|MAO|SSRI|SNRI|NSAID|GABA|SGLT2)$", tok_core)
                )
                if (
                    is_new_cap
                    and tok_core not in _PROPER_MID_PHRASE
                    and not prev.endswith(",")
                    and prev_clean.lower() not in _LOWER_CONNECTORS
                    and any(c.islower() for c in prev_clean)
                ):
                    phrases.append(" ".join(sub).strip(" ,;"))
                    sub = [tok]
                    continue
            sub.append(tok)
        if sub:
            phrases.append(" ".join(sub).strip(" ,;"))

    cleaned: list[str] = []
    seen: set[str] = set()
    for p in phrases:
        p = re.sub(r"\s+", " ", p).strip(" ,;:-")
        if len(p) < 4:
            continue
        low = p.lower()
        if any(bad in low for bad in _ATC_COMBO_NOISE):
            continue
        if low not in seen:
            seen.add(low)
            cleaned.append(p)
    return cleaned


# ---------------------------------------------------------------------------
# 4. FoodOrSupplement Entity Extractor
# ---------------------------------------------------------------------------

_IGNORE_FOOD_BULLET_PREFIXES = (
    "take ",
    "administer ",
    "drink plenty of fluids",
    "no food interactions are expected",
    "ensure adequate hydration",
    "maintain adequate hydration",
)

# Ordered list of (canonical_food_or_supplement, regex_pattern)
_FOOD_ENTITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Alcohol", re.compile(r"\balcohol\b", re.IGNORECASE)),
    ("Grapefruit", re.compile(r"\bgrapefruit\b", re.IGNORECASE)),
    ("St. John's Wort", re.compile(r"\bst\.?\s*john'?s\s+wort\b", re.IGNORECASE)),
    ("Garlic", re.compile(r"\bgarlic\b", re.IGNORECASE)),
    ("Ginger", re.compile(r"\bginger\b", re.IGNORECASE)),
    ("Ginkgo biloba", re.compile(r"\bginkgo(?:\s+biloba)?\b", re.IGNORECASE)),
    ("Ginseng", re.compile(r"\bginseng\b", re.IGNORECASE)),
    ("Bilberry", re.compile(r"\bbilberry\b", re.IGNORECASE)),
    ("Danshen", re.compile(r"\bdanshen\b", re.IGNORECASE)),
    ("Piracetam", re.compile(r"\bpiracetam\b", re.IGNORECASE)),
    ("Chamomile", re.compile(r"\bchamomile\b", re.IGNORECASE)),
    ("Echinacea", re.compile(r"\bechinacea\b", re.IGNORECASE)),
    ("Caffeine", re.compile(r"\bcaffeine\b", re.IGNORECASE)),
    ("Vitamin K", re.compile(r"\bvitamin\s*k\b", re.IGNORECASE)),
    ("Vitamin C", re.compile(r"\bvitamin\s*c\b|\bascorbic acid\b", re.IGNORECASE)),
    ("Potassium", re.compile(r"\bpotassium\b", re.IGNORECASE)),
    ("Sodium / Salt", re.compile(r"\bsalt\b|\bsodium\b", re.IGNORECASE)),
    ("Milk / Dairy", re.compile(r"\bmilk\b|\bdairy\b", re.IGNORECASE)),
    ("Calcium", re.compile(r"\bcalcium\b", re.IGNORECASE)),
    ("Multivalent Ions / Antacids", re.compile(r"\bmultivalent\s+ions?\b|\bantacids?\b|\bdivalent\s+ions?\b", re.IGNORECASE)),
    ("Iron", re.compile(r"\biron\b", re.IGNORECASE)),
    ("Zinc", re.compile(r"\bzinc\b", re.IGNORECASE)),
    ("Copper", re.compile(r"\bcopper\b", re.IGNORECASE)),
    ("Tyramine", re.compile(r"\btyramine\b", re.IGNORECASE)),
    ("Natural Licorice", re.compile(r"\blicorice\b", re.IGNORECASE)),
    ("Bayberry", re.compile(r"\bbayberry\b", re.IGNORECASE)),
    ("Blue Cohosh", re.compile(r"\bblue\s+cohosh\b", re.IGNORECASE)),
    ("Cayenne", re.compile(r"\bcayenne\b", re.IGNORECASE)),
    ("Ephedra", re.compile(r"\bephedra\b", re.IGNORECASE)),
    ("High-Fiber Foods / Bran", re.compile(r"\bbran\b|\bhigh[- ]fiber\b", re.IGNORECASE)),
    ("Fatty Foods", re.compile(r"\bfatty\s+foods?\b|\bhigh[- ]fat\b", re.IGNORECASE)),
    ("Fruit Juice", re.compile(r"\bfruit\s+juice\b|\borange\s+juice\b|\bapple\s+juice\b", re.IGNORECASE)),
    ("Chocolate", re.compile(r"\bchocolate\b", re.IGNORECASE)),
    ("Iodine", re.compile(r"\biodine\b", re.IGNORECASE)),
    ("Avidin (Raw Egg Whites)", re.compile(r"\bavidin\b|\begg-?whites?\b", re.IGNORECASE)),
    ("Ketogenic Diet", re.compile(r"\bketogenic\b", re.IGNORECASE)),
    ("Dietary Supplements (General)", re.compile(r"\bdrastic\s+dietary\s+changes\b", re.IGNORECASE)),
]


def extract_food_conflicts(bullets: list[str]) -> list[tuple[str, str]]:
    """Return list of (FoodOrSupplement_name, bullet_description) for actionable conflicts."""
    results: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in bullets:
        text = re.sub(r"\s+", " ", raw.strip())
        if not text:
            continue
        low = text.lower()
        if low.startswith(_IGNORE_FOOD_BULLET_PREFIXES):
            continue
        # Only parse conflict-oriented sentences (or explicit entity mentions outside benign 'take' instructions)
        matched_any = False
        for entity, pat in _FOOD_ENTITY_PATTERNS:
            if pat.search(text):
                matched_any = True
                key = (entity, text)
                if key not in seen:
                    seen.add(key)
                    results.append(key)
        # Keep uncategorized "Avoid ..." / "Limit ..." if no specific keyword matched
        if not matched_any and (low.startswith("avoid ") or low.startswith("limit ") or low.startswith("do not ")):
            head = text.split(".", 1)[0].strip()
            entity = f"Other Dietary ({head[:48]})"
            key = (entity, text)
            if key not in seen:
                seen.add(key)
                results.append(key)
    return results


# ---------------------------------------------------------------------------
# 5. Repurposing KGC: DrugBank BioEntity IDs & Disease Extraction
# ---------------------------------------------------------------------------

_RE_BIOENTITY = re.compile(r"\bBE\d{6,8}\b")
_RE_CITATION = re.compile(r"\[[A-Z]\d+(?:,\s*[A-Z]\d+)*\]")
_RE_NEGATED_INDICATION = re.compile(
    r"\b(?:not indicated|contraindicated|should not be used|avoid|do not use)\b",
    re.IGNORECASE,
)

_DISEASE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (label, re.compile(pattern, re.IGNORECASE))
    for label, pattern in (
        ("Hypertension", r"\bhypertension\b|\bhigh blood pressure\b|\bhypertensive\b"),
        ("Heart Failure", r"\b(?:congestive )?heart failure\b|\bchf\b"),
        ("Atrial Fibrillation", r"\batrial fibrillation\b"),
        ("Ventricular Arrhythmia", r"\bventricular (?:fibrillation|tachycardia|arrhythmia|premature beats)\b|\barrhythmias?\b"),
        ("Coronary Artery Disease", r"\bcoronary artery disease\b|\bmyocardial infarction\b|\bacute coronary\b"),
        ("Angina Pectoris", r"\bangina(?: pectoris)?\b"),
        ("Thromboembolism / DVT / PE", r"\bthromboemboli[a-z]+\b|\bdeep vein thrombosis\b|\bpulmonary embolism\b|\bthrombosis\b|\bembolism\b"),
        ("Stroke Prevention", r"\bstroke\b"),
        ("Hypercholesterolemia / Dyslipidemia", r"\bhypercholesterolemia\b|\bhyperlipidemia\b|\bdyslipidemia\b|\belevated cholesterol\b"),
        ("Type 2 Diabetes Mellitus", r"\btype\s*(?:2|ii)\s*diabetes\b|\bnon-insulin-dependent diabetes\b"),
        ("Type 1 Diabetes Mellitus", r"\btype\s*(?:1|i)\s*diabetes\b|\binsulin-dependent diabetes\b"),
        ("Diabetes Mellitus", r"\bdiabetes mellitus\b|\bhyperglycemia\b"),
        ("Hypoglycemia", r"\bhypoglycemia\b"),
        ("Gout / Hyperuricemia", r"\bgout\b|\bhyperuricemia\b"),
        ("Osteoporosis", r"\bosteoporosis\b|\bosteopenia\b"),
        ("Hypothyroidism", r"\bhypothyroidism\b"),
        ("Hyperprolactinemia", r"\bhyperprolactinemi[a-z]+\b|\bgalactorrhea\b|\bprolactinoma\b"),
        ("Major Depressive Disorder", r"\bmajor depressive disorder\b|\bdepression\b|\bdepressive disorders?\b"),
        ("Generalized Anxiety Disorder", r"\bgeneralized anxiety disorder\b|\banxiety disorders?\b|\banxiety\b"),
        ("Panic Disorder", r"\bpanic disorder\b"),
        ("Obsessive-Compulsive Disorder", r"\bobsessive[- ]compulsive\b|\bocd\b"),
        ("Bipolar Disorder", r"\bbipolar\b|\bmanic\b"),
        ("Schizophrenia / Psychosis", r"\bschizophrenia\b|\bpsychotic\b|\bpsychosis\b"),
        ("Epilepsy / Seizures", r"\bepilepsy\b|\bseizures?\b|\bconvulsions?\b"),
        ("Neuropathic Pain", r"\bneuropathic pain\b|\bneuralgia\b"),
        ("Migraine", r"\bmigraine\b"),
        ("Parkinson's Disease", r"\bparkinson'?s\b"),
        ("Alzheimer's Disease", r"\balzheimer'?s\b|\bdementia\b"),
        ("ADHD", r"\battention[- ]deficit/hyperactivity\b|\badhd\b"),
        ("Insomnia", r"\binsomnia\b|\bsleep disorders?\b"),
        ("Narcolepsy", r"\bnarcolepsy\b"),
        ("Asthma", r"\basthma\b"),
        ("COPD", r"\bchronic obstructive pulmonary disease\b|\bcopd\b|\bbronchospasm\b"),
        ("Allergic Rhinitis", r"\ballergic rhinitis\b|\ballergies\b|\bhay fever\b"),
        ("GERD / Acid Reflux", r"\bgastro-?oesophageal reflux\b|\bgastroesophageal reflux\b|\bgerd\b|\bheartburn\b"),
        ("Peptic Ulcer Disease", r"\bpeptic ulcer\b|\bduodenal ulcer\b|\bgastric ulcer\b|\bzollinger-ellison\b"),
        ("Nausea & Vomiting", r"\bnausea\b|\bvomiting\b|\bemesis\b"),
        ("Diarrhea", r"\bdiarrhea\b|\bdiarrhoea\b"),
        ("Inflammatory Bowel Disease", r"\bulcerative colitis\b|\bcrohn'?s\b"),
        ("Rheumatoid Arthritis", r"\brheumatoid arthritis\b|\brheumathoid arthritis\b"),
        ("Osteoarthritis", r"\bosteoarthritis\b"),
        ("Musculoskeletal Pain / Spasm", r"\bmusculoskeletal\b|\bmuscle spasms?\b"),
        ("Pain", r"\bpain\b|\bpainful\b|\banalgesia\b"),
        ("Fever", r"\bfever\b|\bpyrexia\b"),
        ("Inflammation", r"\binflammation\b|\binflammatory\b"),
        ("Bacterial Infections", r"\bbacterial infections?\b|\bpneumonia\b|\burinary tract infections?\b|\botitis media\b|\bskin infections?\b|\bsepsis\b"),
        ("Fungal Infections", r"\bfungal infections?\b|\bcandidiasis\b|\baspergillosis\b"),
        ("HIV Infection", r"\bhiv\b|\bhuman immunodeficiency virus\b"),
        ("Hepatitis B / C", r"\bhepatitis [bc]\b|\bhcv\b|\bhbv\b"),
        ("Malaria", r"\bmalaria\b|\bplasmodium\b"),
        ("Tuberculosis", r"\btuberculosis\b"),
        ("Herpes / Viral Infections", r"\bherpes\b|\bcytomegalovirus\b|\binfluenza\b"),
        ("Prostate Cancer", r"\bprostate cancer\b"),
        ("Breast Cancer", r"\bbreast cancer\b"),
        ("Lung Cancer", r"\blung cancer\b|\bnon-small cell lung\b"),
        ("Leukemia / Lymphoma", r"\bleukemia\b|\blymphoma\b|\bmyeloma\b"),
        ("Malignancy / Cancer (Other)", r"\bcarcinoma\b|\bmalignanc\b|\bcancer\b|\btumors?\b"),
        ("Transplant Rejection", r"\btransplant(?:ation)? rejection\b|\borgan rejection\b"),
        ("Psoriasis", r"\bpsoriasis\b"),
        ("Glaucoma", r"\bglaucoma\b|\bocular hypertension\b"),
        ("Overactive Bladder", r"\boveractive bladder\b|\burinary incontinence\b"),
        ("Benign Prostatic Hyperplasia", r"\bbenign prostatic hyperplasia\b|\bbph\b"),
        ("Erectile Dysfunction", r"\berectile dysfunction\b"),
        ("Menopausal Symptoms", r"\bmenopausal\b|\bperimenopausal\b|\bpostmenopausal\b"),
        ("Contraception", r"\bcontraception\b|\bprevent pregnancy\b"),
        ("Edema / Fluid Retention", r"\bedema\b|\boedema\b|\bascites\b"),
        ("Hemorrhage", r"\bhaemorrhage\b|\bhemorrhage\b"),
        ("Anemia", r"\banemia\b|\banaemia\b"),
        ("Iron Overload", r"\biron overload\b|\bhemosiderosis\b"),
        ("General Anesthesia / Sedation", r"\banesthesia\b|\bsedation\b"),
        ("Substance / Alcohol Dependence", r"\balcohol dependence\b|\bsmoking cessation\b|\bopioid dependence\b"),
    )
]


def parse_bioentity_ids(raw_text: str | None) -> list[str]:
    """Extract unique sorted DrugBank BioEntity IDs (e.g., BE0000756) from targets/enzymes."""
    if not raw_text:
        return []
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _RE_BIOENTITY.findall(raw_text):
        if match not in seen:
            seen.add(match)
            ordered.append(match)
    return ordered


def extract_diseases(indication_text: str | None) -> list[str]:
    """Extract canonical Disease/Indication names from DrugBank indication prose."""
    if not indication_text or not indication_text.strip():
        return []
    cleaned = _RE_CITATION.sub("", indication_text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    found: list[str] = []
    seen: set[str] = set()
    for sentence in re.split(r"(?<=[.!?])\s+", cleaned):
        if _RE_NEGATED_INDICATION.search(sentence):
            continue
        for label, pat in _DISEASE_PATTERNS:
            if label not in seen and pat.search(sentence):
                seen.add(label)
                found.append(label)
    return found


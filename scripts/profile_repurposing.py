"""Diagnostic profiler for DrugBank `indication`, `targets`, and `enzymes` fields.

Inspects sentence patterns in `indication` across the 1,701 DDI drugs (and 476-drug cohort)
to design deterministic regex KGC for (:Disease) extraction before rebuilding polypharmacy.rl.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

csv.field_size_limit(2**31 - 1)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_relate_db import resolve_raw_dir, select_induced_cohort  # noqa: E402


def clean_prose(text: str) -> str:
    # Remove DrugBank citation tags like [L41539], [A246609] and bracketed drug links [aspirin]
    text = re.sub(r"\[[A-Z]\d+(?:,\s*[A-Z]\d+)*\]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def main() -> None:
    raw_dir = resolve_raw_dir()
    drugs_all = json.loads(Path("data/processed/drugs.json").read_text(encoding="utf-8"))
    cohort = select_induced_cohort(drugs_all, raw_dir, Path("data/benchmark/ddi_holdout.json"), 350)

    db_rows: dict[str, dict[str, str]] = {}
    with (raw_dir / "drugbank_clean.csv").open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            if not (r.get("type") or "").strip():
                continue
            nm = (r.get("name") or "").strip().lower()
            if nm and nm not in db_rows:
                db_rows[nm] = r

    # 1. Inspect opening phrases of indication sentences in the 476 cohort
    phrase_patterns = Counter()
    indication_samples: list[tuple[str, str]] = []
    target_freq = Counter()
    enzyme_freq = Counter()

    for nm in sorted(cohort):
        r = db_rows.get(nm)
        if not r:
            continue
        for t in (r.get("targets") or "").split():
            target_freq[t] += 1
        for e in (r.get("enzymes") or "").split():
            enzyme_freq[e] += 1

        ind = clean_prose(r.get("indication") or "")
        if not ind:
            continue
        if len(indication_samples) < 20:
            indication_samples.append((r["name"], ind[:220]))

        # Check common trigger phrases
        for pat_name, rx in (
            ("indicated for", re.compile(r"\bindicated\s+(?:for|as|to)\b", re.I)),
            ("used for / to treat", re.compile(r"\bused\s+(?:for|in|to\s+treat|as)\b", re.I)),
            ("treatment of", re.compile(r"\b(?:the\s+)?treatment\s+of\b", re.I)),
            ("management of", re.compile(r"\b(?:the\s+)?management\s+of\b", re.I)),
            ("prevention / prophylaxis", re.compile(r"\b(?:prevention|prophylaxis|prevent)\s+of\b", re.I)),
            ("relief of", re.compile(r"\b(?:the\s+)?relief\s+of\b", re.I)),
            ("to treat / treating", re.compile(r"\b(?:to\s+treat|treating)\b", re.I)),
        ):
            if rx.search(ind):
                phrase_patterns[pat_name] += 1

    print("=" * 78)
    print(f"INDICATION PATTERN COVERAGE ACROSS {len(cohort)} COHORT DRUGS")
    print("=" * 78)
    for k, v in phrase_patterns.most_common():
        print(f"  - {k:<28} {v:>4} / {len(cohort)}")

    print("\nTop 15 shared BE* Targets in cohort (degree >= 2):")
    for t, c in target_freq.most_common(15):
        print(f"  - {t}: {c} drugs")
    print(f"Targets shared by >=2 cohort drugs: {sum(1 for c in target_freq.values() if c >= 2)} / {len(target_freq)}")

    print("\nTop 15 shared BE* Enzymes in cohort (degree >= 2):")
    for e, c in enzyme_freq.most_common(15):
        print(f"  - {e}: {c} drugs")
    print(f"Enzymes shared by >=2 cohort drugs: {sum(1 for c in enzyme_freq.values() if c >= 2)} / {len(enzyme_freq)}")

    print("\nSample cleaned indication snippets:")
    for nm, snip in indication_samples:
        print(f"  * {nm}: {snip}")


if __name__ == "__main__":
    main()


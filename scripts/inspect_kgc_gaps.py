"""Diagnostic script to inspect Phase 1 data-condition gaps before Phase 2 ETL.

Checks:
1. All 86 Interaction Description templates in db_drug_interactions.csv
2. Unmatched pairs in DDI Database.json (58 / 172) and alias candidates
3. ATC-codes patterns for approved DDI drugs & CQ4 hero regimen classes
4. Food interaction bullet patterns in Drug to Food interactions Dataset.json
5. Hero regimen (Warfarin, Acetylsalicylic acid, Amiodarone, Simvastatin, Omeprazole)
   raw pairwise interactions & template coverage
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

csv.field_size_limit(2**31 - 1)

RAW_DIR = Path("Dataset/Raw")


def norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def templatize(desc: str, d1: str, d2: str) -> str:
    pairs = []
    if d1.strip():
        pairs.append((d1.strip(), "<DRUG_1>"))
    if d2.strip():
        pairs.append((d2.strip(), "<DRUG_2>"))
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    out = desc.strip()
    for name, tok in pairs:
        out = re.compile(re.escape(name), re.IGNORECASE).sub(tok, out)
    return re.sub(r"\s+", " ", out)


def main() -> None:
    # 1. Load DDI CSV
    ddi_rows: list[tuple[str, str, str]] = []
    ddi_drugs: set[str] = set()
    ddi_pairs: dict[tuple[str, str], list[str]] = {}
    tmpl_counts: Counter[str] = Counter()

    with (RAW_DIR / "db_drug_interactions.csv").open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            d1, d2, desc = r["Drug 1"].strip(), r["Drug 2"].strip(), r["Interaction Description"].strip()
            n1, n2 = norm(d1), norm(d2)
            ddi_rows.append((n1, n2, desc))
            ddi_drugs.update((n1, n2))
            pair = (n1, n2) if n1 <= n2 else (n2, n1)
            ddi_pairs.setdefault(pair, []).append(desc)
            tmpl_counts[templatize(desc, d1, d2)] += 1

    print("=" * 78)
    print(f"1. ALL {len(tmpl_counts)} DISTINCT INTERACTION TEMPLATES")
    print("=" * 78)
    for i, (t, c) in enumerate(tmpl_counts.most_common(), 1):
        print(f"{i:2d}. [{c:>6,}] {t}")

    # 2. Load DrugBank deduplicated (non-empty type)
    db_full: dict[str, dict[str, str]] = {}
    with (RAW_DIR / "drugbank_clean.csv").open("r", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            if not (r.get("type") or "").strip():
                continue
            n = norm(r.get("name"))
            if n and n not in db_full:
                db_full[n] = r

    approved_ddi = {d for d in ddi_drugs if "approved" in (db_full.get(d, {}).get("groups") or "").lower().split()}
    approved_with_atc = {d for d in approved_ddi if (db_full[d].get("atc-codes") or "").strip()}
    print("\n" + "=" * 78)
    print("2. APPROVED DDI DRUGS & ATC COVERAGE")
    print("=" * 78)
    print(f"Approved DDI drugs: {len(approved_ddi)} / {len(ddi_drugs)}")
    print(f"Approved DDI drugs with atc-codes: {len(approved_with_atc)} / {len(approved_ddi)}")

    # 3. Unmatched pairs in DDI Database.json
    sev_data = json.loads((RAW_DIR / "DDI Database.json").read_text(encoding="utf-8"))
    sev_recs = [x for b in sev_data["drug_interactions"].values() for x in b]
    unmatched_drugs: Counter[str] = Counter()
    unmatched_pairs: list[tuple[str, str, str]] = []
    for x in sev_recs:
        a, b = norm(x["drug_a"]), norm(x["drug_b"])
        pair = (a, b) if a <= b else (b, a)
        if pair not in ddi_pairs:
            unmatched_pairs.append((x["drug_a"], x["drug_b"], x["severity"]))
            if a not in ddi_drugs:
                unmatched_drugs[x["drug_a"]] += 1
            if b not in ddi_drugs:
                unmatched_drugs[x["drug_b"]] += 1

    print("\n" + "=" * 78)
    print(f"3. DDI Database.json UNMATCHED DRUG NAMES ({len(unmatched_drugs)} unique)")
    print("=" * 78)
    for name, cnt in unmatched_drugs.most_common():
        print(f"  - {name} (in {cnt} unmatched records)")

    # 4. Food interaction bullets top patterns
    food_data = json.loads((RAW_DIR / "Drug to Food interactions Dataset.json").read_text(encoding="utf-8"))
    bullet_starts: Counter[str] = Counter()
    avoid_bullets: Counter[str] = Counter()
    all_bullets: Counter[str] = Counter()
    for item in food_data:
        for b in item.get("food_interactions") or []:
            b_clean = re.sub(r"\s+", " ", b.strip())
            all_bullets[b_clean] += 1
            first_word = b_clean.split(" ", 1)[0].lower()
            bullet_starts[first_word] += 1
            if first_word == "avoid":
                # First clause up to period
                head = b_clean.split(".", 1)[0]
                avoid_bullets[head] += 1

    print("\n" + "=" * 78)
    print("4. FOOD INTERACTION BULLET PATTERNS (2,512 total)")
    print("=" * 78)
    print("Top opening words:", bullet_starts.most_common(15))
    print("\nTop 25 'Avoid ...' clauses:")
    for clause, cnt in avoid_bullets.most_common(25):
        print(f"  [{cnt:>3}] {clause}")
    print("\nTop 15 exact bullets overall:")
    for b, cnt in all_bullets.most_common(15):
        print(f"  [{cnt:>3}] {b}")

    # 5. Hero regimen pairwise interactions (Warfarin, Acetylsalicylic acid, Amiodarone, Simvastatin, Omeprazole)
    hero = ["warfarin", "acetylsalicylic acid", "amiodarone", "simvastatin", "omeprazole"]
    print("\n" + "=" * 78)
    print("5. HERO REGIMEN PAIRWISE INTERACTIONS IN RAW CSV")
    print("=" * 78)
    for i in range(len(hero)):
        for j in range(i + 1, len(hero)):
            a, b = hero[i], hero[j]
            pair = (a, b) if a <= b else (b, a)
            descs = ddi_pairs.get(pair, [])
            print(f"  {a} + {b}: {len(descs)} row(s)")
            for d in descs:
                print(f"    -> {d}")


if __name__ == "__main__":
    main()


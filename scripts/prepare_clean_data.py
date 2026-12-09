"""Phase 1.5 data cleaning, KGC normalization, and holdout split script.

Addresses all Phase 1 raw dataset conditions prior to Phase 2 Relate ingestion:
- Deduplicates drugbank_clean.csv (drops blank/stub rows where type == '')
- Deduplicates db_drug_interactions.csv unordered pairs (191,541 -> 191,135)
- Applies 100%-coverage regex KGC (Mechanism + AdverseEffect, isolating Template #1)
- Parses clean ATC Level-4 TherapeuticCategory labels (excluding combination noise)
- Resolves clinical aliases (e.g., Aspirin -> Acetylsalicylic acid)
- Extracts actionable FoodOrSupplement conflicts (ignoring dosing notes)
- Carves out a stratified held-out evaluation set in data/benchmark/ddi_holdout.json
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Allow running directly as `python scripts/prepare_clean_data.py`
sys.path.insert(0, str(Path(__file__).resolve().parent))

from kgc_rules import (  # noqa: E402
    CANONICAL_DRUG_ALIASES,
    extract_ddi_kgc,
    extract_diseases,
    extract_food_conflicts,
    normalize_name,
    parse_atc_level4,
    parse_bioentity_ids,
    resolve_drug_alias,
)

csv.field_size_limit(2**31 - 1)


def resolve_raw_dir(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_dir():
            raise FileNotFoundError(f"Raw directory not found: {path}")
        return path
    for candidate in (Path("Dataset/Raw"), Path("data/raw")):
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("Could not find 'Dataset/Raw' or 'data/raw'.")


def load_clean_drugbank(db_path: Path) -> dict[str, dict[str, object]]:
    """Load deduplicated full DrugBank records (filtering out stub rows with empty type)."""
    drugs: dict[str, dict[str, object]] = {}
    with db_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.DictReader(f):
            if not (row.get("type") or "").strip():
                continue
            name = (row.get("name") or "").strip()
            norm = normalize_name(name)
            if not norm:
                continue
            groups = [g.strip().lower() for g in (row.get("groups") or "").split() if g.strip()]
            status = "approved" if "approved" in groups else (groups[0] if groups else "unknown")
            atc_classes = parse_atc_level4(row.get("atc-codes"))
            targets = parse_bioentity_ids(row.get("targets"))
            enzymes = parse_bioentity_ids(row.get("enzymes"))
            diseases = extract_diseases(row.get("indication"))

            existing = drugs.get(norm)
            if existing is None:
                drugs[norm] = {
                    "name": name,
                    "norm_name": norm,
                    "drugbank_id": (row.get("drugbank-id") or "").strip(),
                    "status": status,
                    "groups": groups,
                    "therapeutic_categories": atc_classes,
                    "targets": targets,
                    "enzymes": enzymes,
                    "diseases": diseases,
                    "has_indication": bool((row.get("indication") or "").strip()),
                }
            else:
                # Merge if a duplicate full row provides missing attributes or approved status
                if status == "approved" and existing["status"] != "approved":
                    existing["status"] = "approved"
                for key, vals in (
                    ("therapeutic_categories", atc_classes),
                    ("targets", targets),
                    ("enzymes", enzymes),
                    ("diseases", diseases),
                ):
                    existing[key] = list(dict.fromkeys([*existing[key], *vals]))
    return drugs


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean & normalize raw polypharmacy datasets.")
    parser.add_argument("--raw-dir", default=None, help="Raw dataset directory")
    parser.add_argument("--out-dir", default="data/processed", help="Output directory for clean data")
    parser.add_argument("--holdout-path", default="data/benchmark/ddi_holdout.json", help="Holdout benchmark output path")
    parser.add_argument("--holdout-per-severity", type=int, default=10, help="Stratified pairs per severity to hold out")
    args = parser.parse_args()

    raw_dir = resolve_raw_dir(args.raw_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    holdout_path = Path(args.holdout_path)
    holdout_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Load clean DrugBank records
    db_drugs = load_clean_drugbank(raw_dir / "drugbank_clean.csv")

    # 2. Process DDI CSV + KGC extraction
    pair_records: dict[tuple[str, str], dict[str, object]] = {}
    ddi_degree: Counter[str] = Counter()
    mech_counts: Counter[str] = Counter()
    effect_counts: Counter[str] = Counter()
    raw_rows = 0
    generic_rows = 0

    with (raw_dir / "db_drug_interactions.csv").open("r", encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.DictReader(f):
            raw_rows += 1
            d1 = resolve_drug_alias(row.get("Drug 1"))
            d2 = resolve_drug_alias(row.get("Drug 2"))
            desc = (row.get("Interaction Description") or "").strip()
            if not d1 or not d2 or d1 == d2:
                continue

            kgc = extract_ddi_kgc(desc)  # raises ValueError if any row is unmatched
            if kgc.is_generic_flag:
                generic_rows += 1

            pair = (d1, d2) if d1 <= d2 else (d2, d1)
            rec = pair_records.get(pair)
            if rec is None:
                pair_records[pair] = {
                    "pair_key": f"{pair[0]}||{pair[1]}",
                    "drug_a": pair[0],
                    "drug_b": pair[1],
                    "descriptions": [desc],
                    "mechanisms": [kgc.mechanism],
                    "adverse_effects": list(kgc.adverse_effects),
                    "is_generic_only": kgc.is_generic_flag,
                    "severity": "Unspecified",
                }
                ddi_degree[pair[0]] += 1
                ddi_degree[pair[1]] += 1
            else:
                if desc not in rec["descriptions"]:
                    rec["descriptions"].append(desc)
                if kgc.mechanism not in rec["mechanisms"]:
                    rec["mechanisms"].append(kgc.mechanism)
                for eff in kgc.adverse_effects:
                    if eff not in rec["adverse_effects"]:
                        rec["adverse_effects"].append(eff)
                if not kgc.is_generic_flag:
                    rec["is_generic_only"] = False

    for rec in pair_records.values():
        for m in rec["mechanisms"]:
            mech_counts[m] += 1
        for e in rec["adverse_effects"]:
            effect_counts[e] += 1

    # 3. Severity enrichment + stratified holdout split from DDI Database.json
    sev_data = json.loads((raw_dir / "DDI Database.json").read_text(encoding="utf-8"))
    sev_recs = [x for bucket in sev_data["drug_interactions"].values() for x in bucket]

    matched_sev_by_level: dict[str, list[dict[str, object]]] = defaultdict(list)
    unmatched_sev = 0
    for item in sev_recs:
        a = resolve_drug_alias(item["drug_a"])
        b = resolve_drug_alias(item["drug_b"])
        pair = (a, b) if a <= b else (b, a)
        if pair in pair_records:
            matched_sev_by_level[item["severity"]].append(
                {
                    "pair_key": f"{pair[0]}||{pair[1]}",
                    "drug_a": pair[0],
                    "drug_b": pair[1],
                    "raw_drug_a": item["drug_a"],
                    "raw_drug_b": item["drug_b"],
                    "severity": item["severity"],
                    "mechanism": item["mechanism"],
                    "effect": item["effect"],
                    "safer_alternative": item["Safer_alternative"],
                    "rationale": item["rationale"],
                }
            )
        else:
            unmatched_sev += 1

    rng = random.Random(42)
    holdout_items: list[dict[str, object]] = []
    holdout_keys: set[str] = set()
    for sev_level in ("Major", "Moderate", "Minor"):
        candidates = sorted(matched_sev_by_level[sev_level], key=lambda x: str(x["pair_key"]))
        rng.shuffle(candidates)
        chosen = candidates[: args.holdout_per_severity]
        for c in chosen:
            if str(c["pair_key"]) not in holdout_keys:
                holdout_keys.add(str(c["pair_key"]))
                holdout_items.append(c)

    enriched_count = 0
    for sev_level, items in matched_sev_by_level.items():
        for item in items:
            pkey = str(item["pair_key"])
            if pkey in holdout_keys:
                continue  # leak-free holdout
            a, b = str(item["drug_a"]), str(item["drug_b"])
            pair = (a, b) if a <= b else (b, a)
            pair_records[pair]["severity"] = sev_level
            enriched_count += 1

    # 4. Drug nodes (all drugs appearing in DDI pairs, enriched with clean DrugBank metadata)
    active_drugs = sorted(ddi_degree.keys())
    drug_nodes: list[dict[str, object]] = []
    missing_db = 0
    for norm in active_drugs:
        meta = db_drugs.get(norm)
        if meta is None:
            missing_db += 1
            drug_nodes.append(
                {
                    "norm_name": norm,
                    "name": norm.title(),
                    "drugbank_id": "",
                    "status": "unknown",
                    "degree": ddi_degree[norm],
                    "therapeutic_categories": [],
                    "targets": [],
                    "enzymes": [],
                    "diseases": [],
                }
            )
        else:
            drug_nodes.append(
                {
                    "norm_name": norm,
                    "name": meta["name"],
                    "drugbank_id": meta["drugbank_id"],
                    "status": meta["status"],
                    "degree": ddi_degree[norm],
                    "therapeutic_categories": meta["therapeutic_categories"],
                    "targets": meta["targets"],
                    "enzymes": meta["enzymes"],
                    "diseases": meta["diseases"],
                }
            )

    # 5. FoodOrSupplement conflicts
    food_raw = json.loads((raw_dir / "Drug to Food interactions Dataset.json").read_text(encoding="utf-8"))
    food_edges: list[dict[str, str]] = []
    active_set = set(active_drugs)
    food_entities: Counter[str] = Counter()
    for item in food_raw:
        dnorm = resolve_drug_alias(item.get("name"))
        if dnorm not in active_set:
            continue
        conflicts = extract_food_conflicts(item.get("food_interactions") or [])
        for entity, desc in conflicts:
            food_edges.append(
                {
                    "drug_norm": dnorm,
                    "food_or_supplement": entity,
                    "description": desc,
                }
            )
            food_entities[entity] += 1

    # 6. Write clean artifacts
    (out_dir / "drugs.json").write_text(json.dumps(drug_nodes, indent=2), encoding="utf-8")
    (out_dir / "aliases.json").write_text(json.dumps(CANONICAL_DRUG_ALIASES, indent=2), encoding="utf-8")
    (out_dir / "food_interactions.json").write_text(json.dumps(food_edges, indent=2), encoding="utf-8")
    with (out_dir / "interactions.jsonl").open("w", encoding="utf-8") as f:
        for rec in pair_records.values():
            f.write(json.dumps(rec) + "\n")
    holdout_path.write_text(json.dumps(holdout_items, indent=2), encoding="utf-8")

    # 7. Verification Report + Hero Regimen Sanity Check
    print("=" * 78)
    print("PHASE 1.5 CLEANING & KGC NORMALIZATION SUMMARY")
    print("=" * 78)
    print(f"Raw DDI rows processed:         {raw_rows:,} (100.00% KGC matched)")
    print(f"Unique unordered DDI pairs:     {len(pair_records):,}")
    print(f"Generic-only Template #1 pairs: {sum(1 for r in pair_records.values() if r['is_generic_only']):,}")
    print(f"Active DDI Drug nodes:          {len(drug_nodes):,} (missing DrugBank: {missing_db})")
    print(f"  - Approved Drug nodes:        {sum(1 for d in drug_nodes if d['status'] == 'approved'):,}")
    print(f"  - With >=1 ATC Level-4 class: {sum(1 for d in drug_nodes if d['therapeutic_categories']):,}")
    print(f"  - With >=1 Target (BE*):      {sum(1 for d in drug_nodes if d['targets']):,}")
    print(f"  - With >=1 Enzyme (BE*):      {sum(1 for d in drug_nodes if d['enzymes']):,}")
    print(f"  - With >=1 Disease (KGC):     {sum(1 for d in drug_nodes if d['diseases']):,}")
    print(f"Distinct Mechanism types:       {len(mech_counts)}")
    for m, c in mech_counts.most_common():
        print(f"  - {m:<42} {c:>7,}")
    print(f"Distinct AdverseEffect nodes:   {len(effect_counts)} (top 12 below)")
    for e, c in effect_counts.most_common(12):
        print(f"  - {e:<42} {c:>7,}")
    print(f"DDI Database.json matched:      {sum(len(v) for v in matched_sev_by_level.values())} / {len(sev_recs)} (unmatched={unmatched_sev})")
    print(f"  - Held out for Phase 4 eval:  {len(holdout_items)} -> {holdout_path}")
    print(f"  - Severity enriched pairs:    {enriched_count}")
    print(f"Food conflict edges extracted:  {len(food_edges):,} across {len(food_entities)} entities")
    print(f"  - Top 10 FoodOrSupplement:    {food_entities.most_common(10)}")

    # Hero regimen sanity check: Warfarin, Aspirin, Amiodarone, Simvastatin, Omeprazole
    hero_inputs = ["Warfarin", "Aspirin", "Amiodarone", "Simvastatin", "Omeprazole"]
    hero_resolved = [resolve_drug_alias(x) for x in hero_inputs]
    drug_by_norm = {d["norm_name"]: d for d in drug_nodes}
    print("\n" + "=" * 78)
    print(f"HERO REGIMEN SANITY CHECK: {hero_inputs} -> {hero_resolved}")
    print("=" * 78)
    for dn in hero_resolved:
        d = drug_by_norm[dn]
        print(f"  Drug: {d['name']} ({d['drugbank_id']}) | status={d['status']} | deg={d['degree']} | classes={d['therapeutic_categories']}")

    effect_pairs: dict[str, list[str]] = defaultdict(list)
    regimen_deg: Counter[str] = Counter()
    for i in range(len(hero_resolved)):
        for j in range(i + 1, len(hero_resolved)):
            a, b = hero_resolved[i], hero_resolved[j]
            pair = (a, b) if a <= b else (b, a)
            rec = pair_records.get(pair)
            if rec:
                regimen_deg[a] += 1
                regimen_deg[b] += 1
                for eff in rec["adverse_effects"]:
                    effect_pairs[str(eff)].append(f"{a} + {b} ({', '.join(rec['mechanisms'])})")

    print("\nCQ2 Toxicity Convergence (>=2 pairs):")
    for eff, plist in sorted(effect_pairs.items(), key=lambda kv: len(kv[1]), reverse=True):
        if len(plist) >= 2:
            print(f"  - {eff} ({len(plist)} pairs): {plist}")

    print("\nCQ3 Regimen Bottleneck Ranking:")
    for dn, cnt in regimen_deg.most_common():
        print(f"  - {dn}: {cnt} / {len(hero_resolved) - 1} conflicts (total_deg={drug_by_norm[dn]['degree']})")

    food_by_drug: dict[str, list[str]] = defaultdict(list)
    for fe in food_edges:
        if fe["drug_norm"] in set(hero_resolved):
            food_by_drug[fe["drug_norm"]].append(fe["food_or_supplement"])
    print("\nCQ5 Hero Regimen Food/Supplement Flags:")
    for dn in hero_resolved:
        print(f"  - {dn}: {sorted(set(food_by_drug.get(dn, [])))}")


if __name__ == "__main__":
    main()


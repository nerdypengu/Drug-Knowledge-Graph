"""Phase 1 data profiling script for the Offline Polypharmacy Knowledge Graph.

Inspects raw CSV/JSON datasets (row counts, headers/keys, null rates),
computes normalized drug-name join overlap between DDI and DrugBank 5.1.10,
and extracts the top 15 sentence templates in `Interaction Description`.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any


csv.field_size_limit(2**31 - 1)


def normalize_name(name: str | None) -> str:
    """Normalize a drug name for deterministic cross-dataset joining."""
    if not name:
        return ""
    text = name.strip().lower()
    text = re.sub(r"\s+", " ", text)
    return text


def is_missing(value: Any) -> bool:
    """Return True if a CSV/JSON field should be counted as null/empty."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def resolve_raw_dir(explicit: str | None) -> Path:
    """Locate raw dataset directory, preferring explicit path, data/raw, then Dataset/Raw."""
    if explicit:
        path = Path(explicit)
        if not path.is_dir():
            raise FileNotFoundError(f"Raw directory not found: {path}")
        return path
    for candidate in (Path("data/raw"), Path("Dataset/Raw")):
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("Could not find 'data/raw' or 'Dataset/Raw' directory.")


def profile_csv(path: Path) -> tuple[int, list[str], dict[str, int]]:
    """Profile row count, headers, and null counts for a CSV file."""
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        headers = list(reader.fieldnames or [])
        null_counts = {col: 0 for col in headers}
        row_count = 0
        for row in reader:
            row_count += 1
            for col in headers:
                if is_missing(row.get(col)):
                    null_counts[col] += 1
    return row_count, headers, null_counts


def extract_json_records(data: Any) -> tuple[str, list[dict[str, Any]]]:
    """Flatten known JSON shapes into (structure_label, records)."""
    if isinstance(data, list):
        records = [r for r in data if isinstance(r, dict)]
        return f"list[{len(data)}]", records
    if isinstance(data, dict):
        # e.g. DDI Database.json: {"drug_interactions": {"major": [...], "moderate": [...]}}
        if "drug_interactions" in data and isinstance(data["drug_interactions"], dict):
            records: list[dict[str, Any]] = []
            buckets: list[str] = []
            for bucket, items in data["drug_interactions"].items():
                if isinstance(items, list):
                    buckets.append(f"{bucket}={len(items)}")
                    for item in items:
                        if isinstance(item, dict):
                            rec = dict(item)
                            rec["_severity_bucket"] = bucket
                            records.append(rec)
            return f"dict(drug_interactions: {', '.join(buckets)})", records
        return f"dict(keys={list(data.keys())})", [data]
    return type(data).__name__, []


def profile_json(path: Path) -> tuple[str, int, list[str], dict[str, int], list[dict[str, Any]]]:
    """Profile structure, record count, keys, and null counts for a JSON file."""
    with path.open("r", encoding="utf-8", errors="replace") as f:
        data = json.load(f)
    structure, records = extract_json_records(data)
    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for rec in records:
        for k in rec:
            if k not in seen_keys:
                seen_keys.add(k)
                all_keys.append(k)
    null_counts = {k: 0 for k in all_keys}
    for rec in records:
        for k in all_keys:
            if is_missing(rec.get(k)):
                null_counts[k] += 1
    return structure, len(records), all_keys, null_counts, records


def templatize_description(desc: str, drug1: str, drug2: str) -> str:
    """Replace occurrences of Drug 1 and Drug 2 in description with placeholders."""
    pairs = []
    if drug1.strip():
        pairs.append((drug1.strip(), "<DRUG_1>"))
    if drug2.strip():
        pairs.append((drug2.strip(), "<DRUG_2>"))
    # Replace longest drug name first to prevent partial overlap collisions
    pairs.sort(key=lambda p: len(p[0]), reverse=True)

    result = desc.strip()
    for name, token in pairs:
        pattern = re.compile(re.escape(name), re.IGNORECASE)
        result = pattern.sub(token, result)
    result = re.sub(r"\s+", " ", result)
    return result


def print_section(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def print_null_table(headers: list[str], null_counts: dict[str, int], total: int) -> None:
    for col in headers:
        nulls = null_counts[col]
        pct = (nulls / total * 100.0) if total else 0.0
        print(f"  - {col:<28} nulls: {nulls:>7} / {total} ({pct:6.2f}%)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile raw polypharmacy datasets.")
    parser.add_argument("--raw-dir", default=None, help="Path to raw dataset directory")
    args = parser.parse_args()

    raw_dir = resolve_raw_dir(args.raw_dir)
    print(f"Profiling directory: {raw_dir.resolve()}")

    files = sorted(p for p in raw_dir.iterdir() if p.is_file())
    print("Files found:")
    for p in files:
        print(f"  - {p.name} ({p.stat().st_size:,} bytes)")

    json_records_by_file: dict[str, list[dict[str, Any]]] = {}

    # 1. File-level profiling (row counts, headers, null rates)
    for p in files:
        suffix = p.suffix.lower()
        if suffix == ".csv":
            print_section(f"CSV: {p.name}")
            rows, headers, null_counts = profile_csv(p)
            print(f"Row count: {rows:,}")
            print(f"Column count: {len(headers)}")
            print("Columns & null rates:")
            print_null_table(headers, null_counts, rows)
        elif suffix == ".json":
            print_section(f"JSON: {p.name}")
            structure, count, keys, null_counts, records = profile_json(p)
            json_records_by_file[p.name] = records
            print(f"Structure: {structure}")
            print(f"Record count: {count:,}")
            print(f"Fields ({len(keys)}):")
            print_null_table(keys, null_counts, count)

    # 2. DrugBank enrichment specifics + DDI overlap + top 15 templates
    ddi_path = raw_dir / "db_drug_interactions.csv"
    db_path = raw_dir / "drugbank_clean.csv"

    ddi_drugs: set[str] = set()
    ddi_drug1_set: set[str] = set()
    ddi_drug2_set: set[str] = set()
    ddi_unordered_pairs: set[tuple[str, str]] = set()
    template_counts: Counter[str] = Counter()
    template_examples: dict[str, str] = {}
    ddi_rows = 0

    if ddi_path.exists():
        with ddi_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ddi_rows += 1
                d1 = row.get("Drug 1") or ""
                d2 = row.get("Drug 2") or ""
                desc = row.get("Interaction Description") or ""
                n1, n2 = normalize_name(d1), normalize_name(d2)
                if n1:
                    ddi_drugs.add(n1)
                    ddi_drug1_set.add(n1)
                if n2:
                    ddi_drugs.add(n2)
                    ddi_drug2_set.add(n2)
                if n1 and n2:
                    pair = (n1, n2) if n1 <= n2 else (n2, n1)
                    ddi_unordered_pairs.add(pair)
                if desc.strip():
                    tmpl = templatize_description(desc, d1, d2)
                    template_counts[tmpl] += 1
                    if tmpl not in template_examples:
                        template_examples[tmpl] = desc.strip()

    db_drugs_all: set[str] = set()
    db_drugs_approved: set[str] = set()
    db_drugs_with_atc: set[str] = set()
    db_name_counts: Counter[str] = Counter()
    db_group_counts: Counter[str] = Counter()
    db_rows = 0
    db_full_rows = 0
    db_blank_name_rows = 0
    db_stub_named_rows = 0
    db_with_atc = 0
    db_with_targets = 0
    db_with_indication = 0

    if db_path.exists():
        with db_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                db_rows += 1
                norm = normalize_name(row.get("name"))
                has_type = not is_missing(row.get("type"))
                if has_type:
                    db_full_rows += 1
                elif not norm:
                    db_blank_name_rows += 1
                else:
                    db_stub_named_rows += 1

                groups_raw = (row.get("groups") or "").strip()
                groups = [g.strip().lower() for g in groups_raw.split() if g.strip()]
                for g in groups:
                    db_group_counts[g] += 1
                if norm:
                    db_name_counts[norm] += 1
                    db_drugs_all.add(norm)
                    if "approved" in groups:
                        db_drugs_approved.add(norm)
                    if not is_missing(row.get("atc-codes")):
                        db_drugs_with_atc.add(norm)
                if not is_missing(row.get("atc-codes")):
                    db_with_atc += 1
                if not is_missing(row.get("targets")):
                    db_with_targets += 1
                if not is_missing(row.get("indication")):
                    db_with_indication += 1

    dup_names_total = sum(1 for c in db_name_counts.values() if c > 1)
    dup_names_ddi = sum(1 for n, c in db_name_counts.items() if c > 1 and n in ddi_drugs)

    print_section("DRUGBANK 5.1.10 ENRICHMENT SUMMARY")
    print(f"Total DrugBank rows: {db_rows:,} (unique normalized names: {len(db_drugs_all):,})")
    print(f"  - Full drug rows (non-empty 'type'):   {db_full_rows:,}")
    print(f"  - Stub rows with empty 'name':         {db_blank_name_rows:,}")
    print(f"  - Stub rows with 'name' & empty 'type':{db_stub_named_rows:,}")
    print(f"  - Duplicate normalized names:          {dup_names_total:,} (among DDI drugs: {dup_names_ddi:,})")
    print(f"Unique normalized names with 'approved' in groups: {len(db_drugs_approved):,}")
    print(f"Rows with non-empty atc-codes:  {db_with_atc:,} ({db_with_atc / db_rows * 100:.2f}%)" if db_rows else "")
    print(f"DDI drugs with non-empty atc-codes: {len(ddi_drugs & db_drugs_with_atc):,} / {len(ddi_drugs):,}")
    print(f"Rows with non-empty targets:    {db_with_targets:,} ({db_with_targets / db_rows * 100:.2f}%)" if db_rows else "")
    print(f"Rows with non-empty indication: {db_with_indication:,} ({db_with_indication / db_rows * 100:.2f}%)" if db_rows else "")
    print("Group token counts:")
    for grp, cnt in db_group_counts.most_common():
        print(f"  - {grp:<20} {cnt:,}")

    print_section("NORMALIZED DRUG-NAME JOIN OVERLAP")
    overlap_all = ddi_drugs & db_drugs_all
    overlap_approved = ddi_drugs & db_drugs_approved
    missing_from_db = ddi_drugs - db_drugs_all
    print(f"Unique normalized drugs in db_drug_interactions.csv: {len(ddi_drugs):,}")
    print(f"  - Drug 1 unique: {len(ddi_drug1_set):,} | Drug 2 unique: {len(ddi_drug2_set):,}")
    print(f"  - Unique unordered pairs: {len(ddi_unordered_pairs):,} / {ddi_rows:,} rows")
    print(f"Overlap with drugbank_clean.csv (all):      {len(overlap_all):,} / {len(ddi_drugs):,} ({len(overlap_all) / len(ddi_drugs) * 100:.2f}%)")
    print(f"Overlap with drugbank_clean.csv (approved): {len(overlap_approved):,} / {len(ddi_drugs):,} ({len(overlap_approved) / len(ddi_drugs) * 100:.2f}%)")
    print(f"DDI drugs missing from drugbank_clean.csv:  {len(missing_from_db):,}")
    if missing_from_db:
        sample_missing = sorted(missing_from_db)[:15]
        print(f"  Sample missing: {sample_missing}")

    # Also check DDI pair coverage when filtering to approved DrugBank drugs
    if ddi_path.exists() and db_drugs_approved:
        both_in_all = 0
        both_in_approved = 0
        with ddi_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                n1 = normalize_name(row.get("Drug 1"))
                n2 = normalize_name(row.get("Drug 2"))
                if n1 in db_drugs_all and n2 in db_drugs_all:
                    both_in_all += 1
                if n1 in db_drugs_approved and n2 in db_drugs_approved:
                    both_in_approved += 1
        print(f"DDI rows where BOTH drugs match DrugBank (all):      {both_in_all:,} / {ddi_rows:,} ({both_in_all / ddi_rows * 100:.2f}%)")
        print(f"DDI rows where BOTH drugs match DrugBank (approved): {both_in_approved:,} / {ddi_rows:,} ({both_in_approved / ddi_rows * 100:.2f}%)")

    # Check JSON dataset overlap with DDI & DrugBank
    food_recs = json_records_by_file.get("Drug to Food interactions Dataset.json", [])
    if food_recs:
        food_drugs = {normalize_name(r.get("name")) for r in food_recs if normalize_name(r.get("name"))}
        total_food_entries = sum(len(r.get("food_interactions") or []) for r in food_recs)
        print(f"Drug-Food JSON unique drugs: {len(food_drugs):,} (total interaction bullets: {total_food_entries:,})")
        print(f"  - Overlap with DDI drugs:      {len(food_drugs & ddi_drugs):,} ({len(food_drugs & ddi_drugs) / len(food_drugs) * 100:.2f}%)")
        print(f"  - Overlap with DrugBank (all): {len(food_drugs & db_drugs_all):,} ({len(food_drugs & db_drugs_all) / len(food_drugs) * 100:.2f}%)")

    sev_recs = json_records_by_file.get("DDI Database.json", [])
    if sev_recs:
        sev_drugs = set()
        sev_pairs = set()
        for r in sev_recs:
            na = normalize_name(r.get("drug_a"))
            nb = normalize_name(r.get("drug_b"))
            if na:
                sev_drugs.add(na)
            if nb:
                sev_drugs.add(nb)
            if na and nb:
                sev_pairs.add((na, nb) if na <= nb else (nb, na))
        print(f"200-DDI JSON unique drugs: {len(sev_drugs):,} across {len(sev_recs):,} records")
        print(f"  - Overlap with DDI drugs:      {len(sev_drugs & ddi_drugs):,} ({len(sev_drugs & ddi_drugs) / len(sev_drugs) * 100:.2f}%)")
        print(f"  - Overlap with DrugBank (all): {len(sev_drugs & db_drugs_all):,} ({len(sev_drugs & db_drugs_all) / len(sev_drugs) * 100:.2f}%)")
        print(f"  - Pair overlap with DDI CSV:   {len(sev_pairs & ddi_unordered_pairs):,} / {len(sev_pairs):,}")

    print_section("TOP 15 REGEX SENTENCE TEMPLATES IN 'Interaction Description'")
    print(f"Total distinct exact templates: {len(template_counts):,} across {ddi_rows:,} rows")
    cumulative = 0
    for idx, (tmpl, cnt) in enumerate(template_counts.most_common(15), start=1):
        cumulative += cnt
        pct = cnt / ddi_rows * 100.0 if ddi_rows else 0.0
        cum_pct = cumulative / ddi_rows * 100.0 if ddi_rows else 0.0
        print(f"\n#{idx:2d} | count={cnt:>7,} ({pct:5.2f}%, cum={cum_pct:6.2f}%)")
        print(f"  Template: {tmpl}")
        print(f"  Example : {template_examples[tmpl]}")


if __name__ == "__main__":
    main()


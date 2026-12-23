"""Layer-3 Pluggable Country Formulary Builder: US openFDA Drugs@FDA -> data/formularies/us_fda.rl.

Builds an isolated Relate (.rl) country formulary graph linking US FDA marketed
Prescription and Over-the-counter products from Dataset/drug-drugsfda-0001-of-0001.json
to canonical DrugBank norms in data/polypharmacy.rl without mutating or bloating
the core 50 MB biomedical KG.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import relate

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_FDA_JSON = ROOT_DIR / "Dataset" / "drug-drugsfda-0001-of-0001.json"
DEFAULT_KB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_OUT_DB = ROOT_DIR / "data" / "formularies" / "us_fda.rl"
DEFAULT_STATS_JSON = ROOT_DIR / "data" / "formularies" / "us_fda_stats.json"

ACTIVE_MARKETING_STATUSES = {"Prescription", "Over-the-counter"}

# US Adopted Names (USAN) / FDA spellings -> canonical DrugBank norm_name
USAN_TO_DB: dict[str, str] = {
    "aspirin": "acetylsalicylic acid",
    "rifampin": "rifampicin",
    "ursodiol": "ursodeoxycholic acid",
    "valacyclovir": "valaciclovir",
    "albuterol": "salbutamol",
    "meperidine": "pethidine",
    "acetaminophen": "acetaminophen",
    "paracetamol": "acetaminophen",
    "cyclosporine": "cyclosporine",
    "tacrolimus": "tacrolimus",
    "glyburide": "glyburide",
}

_SALT_RE = re.compile(
    r"(?:\s+(?:sodium|potassium|hydrochloride|dihydrochloride|hcl|maleate|tartrate|bitartrate|"
    r"mesylate|calcium|sulfate|bisulfate|acetate|besylate|fumarate|succinate|citrate|"
    r"phosphate|disodium|monohydrate|trihydrate|hydrate|bromide|hydrobromide|chloride|"
    r"nitrate|gluconate|lactate|stearate|pamoate|tosylate|tromethamine|olamine|"
    r"estolate|ethylsuccinate|palmitate|propionate|valerate|furoate|dipropionate|"
    r"acetonide|hexacetonide|tebutate|decanoate|enanthate|cypionate|undecylenate|anhydrous))+$",
    re.IGNORECASE,
)


def resolve_fda_ingredient(raw_name: str, drug_lookup: dict[str, dict[str, str]]) -> dict[str, str] | None:
    """Resolve an FDA active ingredient name to a canonical DrugBank node dict."""
    nm = re.sub(r"\s+", " ", str(raw_name or "").strip().lower())
    if not nm:
        return None
    base = _SALT_RE.sub("", nm).strip()
    for cand in (nm, base, USAN_TO_DB.get(nm, ""), USAN_TO_DB.get(base, "")):
        if cand and cand in drug_lookup:
            return drug_lookup[cand]
    return None


def ingest_us_fda(
    fda_json_path: Path = DEFAULT_FDA_JSON,
    kb_path: Path = DEFAULT_KB_PATH,
    out_db_path: Path = DEFAULT_OUT_DB,
    stats_path: Path = DEFAULT_STATS_JSON,
) -> dict[str, Any]:
    """Ingest active US FDA Drugs@FDA products into an isolated country formulary Relate DB."""
    if not fda_json_path.is_file():
        raise FileNotFoundError(f"openFDA JSON not found: {fda_json_path}")

    with relate.connect(str(kb_path), read_only=True) as kb_conn:
        kb_rows = kb_conn.execute(
            "MATCH (d:Drug) RETURN d.norm_name AS norm, d.name AS name, d.drugbank_id AS db_id"
        ).fetchall()
    drug_lookup = {
        str(r["norm"]): {"norm": str(r["norm"]), "name": str(r["name"]), "db_id": str(r["db_id"])}
        for r in kb_rows
    }

    payload = json.loads(fda_json_path.read_text(encoding="utf-8"))
    results = payload.get("results") or []

    product_rows: list[dict[str, Any]] = []
    seen_skus: set[str] = set()
    drug_summary: dict[str, dict[str, Any]] = {}
    total_scanned_products = 0
    active_products = 0

    for rec in results:
        app_no = str(rec.get("application_number") or "").strip()
        sponsor = str(rec.get("sponsor_name") or "").strip()
        for prod in rec.get("products") or []:
            total_scanned_products += 1
            mstatus = str(prod.get("marketing_status") or "").strip()
            if mstatus not in ACTIVE_MARKETING_STATUSES:
                continue
            active_products += 1

            ings = prod.get("active_ingredients") or []
            matched_infos: list[dict[str, str]] = []
            seen_norms_in_prod: set[str] = set()
            for ing in ings:
                info = resolve_fda_ingredient(ing.get("name", ""), drug_lookup)
                if info and info["norm"] not in seen_norms_in_prod:
                    seen_norms_in_prod.add(info["norm"])
                    matched_infos.append(info)
            if not matched_infos:
                continue

            pnum = str(prod.get("product_number") or "001").strip()
            brand = str(prod.get("brand_name") or "").strip()
            dosage_form = str(prod.get("dosage_form") or "").strip()
            route = str(prod.get("route") or "").strip()
            strengths = "; ".join(
                f"{str(i.get('name') or '').strip()} {str(i.get('strength') or '').strip()}".strip()
                for i in ings
            )
            is_combo = len(ings) > 1
            pname = f"{brand} ({dosage_form})".strip() if brand else f"{matched_infos[0]['name']} ({dosage_form})"

            for info in matched_infos:
                dnorm = info["norm"]
                sku = f"US:{app_no}:{pnum}:{dnorm}"
                if sku in seen_skus:
                    continue
                seen_skus.add(sku)

                product_rows.append(
                    {
                        "sku": sku,
                        "country": "US",
                        "drug_norm": dnorm,
                        "drug_name": info["name"],
                        "drugbank_id": info["db_id"],
                        "product_name": pname,
                        "brand": brand or info["name"],
                        "dosage": strengths[:240],
                        "route": route,
                        "marketing_status": mstatus,
                        "application_number": app_no,
                        "sponsor_name": sponsor,
                        "is_combination": is_combo,
                    }
                )
                ent = drug_summary.setdefault(
                    dnorm,
                    {
                        "drug_norm": dnorm,
                        "drug_name": info["name"],
                        "drugbank_id": info["db_id"],
                        "country": "US",
                        "product_count": 0,
                        "statuses": set(),
                        "routes": set(),
                        "brands": [],
                    },
                )
                ent["product_count"] += 1
                ent["statuses"].add(mstatus)
                if route:
                    ent["routes"].add(route)
                if brand and brand not in ent["brands"] and len(ent["brands"]) < 5:
                    ent["brands"].append(brand)

    out_db_path.parent.mkdir(parents=True, exist_ok=True)
    if out_db_path.exists():
        out_db_path.unlink()
    wal = out_db_path.with_suffix(out_db_path.suffix + ".wal")
    if wal.exists():
        wal.unlink()

    drug_nodes = [
        {
            "drug_norm": v["drug_norm"],
            "drug_name": v["drug_name"],
            "drugbank_id": v["drugbank_id"],
            "country": "US",
            "product_count": v["product_count"],
            "marketing_statuses": ", ".join(sorted(v["statuses"])),
            "routes": ", ".join(sorted(v["routes"]))[:160],
            "sample_brands": " | ".join(v["brands"]),
        }
        for v in sorted(drug_summary.values(), key=lambda x: x["drug_norm"])
    ]

    with relate.connect(str(out_db_path), read_only=False) as conn:
        conn.execute(
            "CREATE CONSTRAINT fd_norm_uniq IF NOT EXISTS FOR (fd:FormularyDrug) REQUIRE fd.drug_norm IS UNIQUE"
        )
        conn.execute(
            "CREATE CONSTRAINT cp_sku_uniq IF NOT EXISTS FOR (cp:CountryProduct) REQUIRE cp.sku IS UNIQUE"
        )

        batch_size = 500
        for i in range(0, len(drug_nodes), batch_size):
            conn.execute(
                """
                UNWIND $rows AS r
                MERGE (fd:FormularyDrug {drug_norm: r.drug_norm})
                SET fd.drug_name = r.drug_name,
                    fd.drugbank_id = r.drugbank_id,
                    fd.country = r.country,
                    fd.product_count = r.product_count,
                    fd.marketing_statuses = r.marketing_statuses,
                    fd.routes = r.routes,
                    fd.sample_brands = r.sample_brands
                """,
                {"rows": drug_nodes[i : i + batch_size]},
            )

        for i in range(0, len(product_rows), batch_size):
            conn.execute(
                """
                UNWIND $rows AS r
                MATCH (fd:FormularyDrug {drug_norm: r.drug_norm})
                MERGE (cp:CountryProduct {sku: r.sku})
                SET cp.country = r.country,
                    cp.drug_norm = r.drug_norm,
                    cp.drug_name = r.drug_name,
                    cp.drugbank_id = r.drugbank_id,
                    cp.product_name = r.product_name,
                    cp.brand = r.brand,
                    cp.dosage = r.dosage,
                    cp.route = r.route,
                    cp.marketing_status = r.marketing_status,
                    cp.application_number = r.application_number,
                    cp.sponsor_name = r.sponsor_name,
                    cp.is_combination = r.is_combination
                MERGE (fd)-[:HAS_COUNTRY_PRODUCT]->(cp)
                """,
                {"rows": product_rows[i : i + batch_size]},
            )
        conn.commit()
        conn.flush()

    db_size_mb = round(out_db_path.stat().st_size / (1024 * 1024), 2)
    stats = {
        "country": "US",
        "source": "openFDA Drugs@FDA",
        "applications_scanned": len(results),
        "products_scanned": total_scanned_products,
        "active_us_marketed_products": active_products,
        "matched_drugbank_drugs": len(drug_nodes),
        "ingested_country_product_links": len(product_rows),
        "out_db_path": str(out_db_path),
        "db_size_mb": db_size_mb,
    }
    stats_path.write_text(json.dumps(stats, indent=2), encoding="utf-8")
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Build US openFDA Drugs@FDA country formulary RelateDB store.")
    parser.add_argument("--fda-json", type=Path, default=DEFAULT_FDA_JSON)
    parser.add_argument("--kb-db", type=Path, default=DEFAULT_KB_PATH)
    parser.add_argument("--out-db", type=Path, default=DEFAULT_OUT_DB)
    args = parser.parse_args()
    stats = ingest_us_fda(args.fda_json, args.kb_db, args.out_db)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()

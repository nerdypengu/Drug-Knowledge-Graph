"""Phase 2 Extension: Ingest Apotek K24 (k24klik.com) Indonesian products into polypharmacy.rl.

Links commercial Indonesian pharmacy products (:LocalProduct) to canonical DrugBank
nodes (:Drug) via [:CONTAINS_ACTIVE_INGREDIENT] so clinicians can see real local
availability, pricing (IDR), unit, packaging, dosage, and BPOM/KFA metadata when
evaluating regimens and safer alternatives.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import relate

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_JSONL_PATH = ROOT_DIR / "Dataset" / "Raw" / "k24klik_products.jsonl"
DEFAULT_DB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
MAX_DB_BYTES = 50 * 1024 * 1024

# Common Indonesian pharmaceutical spelling -> canonical DrugBank norm_name
ID_TO_EN_DRUG: dict[str, str] = {
    "asam asetilsalisilat": "acetylsalicylic acid",
    "acetyl salicylic acid": "acetylsalicylic acid",
    "acetosal": "acetylsalicylic acid",
    "asetosal": "acetylsalicylic acid",
    "aspirin": "acetylsalicylic acid",
    "asam mefenamat": "mefenamic acid",
    "asam traneksamat": "tranexamic acid",
    "asam folat": "folic acid",
    "paracetamol": "acetaminophen",
    "parasetamol": "acetaminophen",
    "asetaminofen": "acetaminophen",
    "isoniazide": "isoniazid",
    "rifampisin": "rifampicin",
    "seftriakson": "ceftriaxone",
    "sefadroksil": "cefadroxil",
    "sefotaksim": "cefotaxime",
    "seftazidim": "ceftazidime",
    "sefiksim": "cefixime",
    "siprofloksasin": "ciprofloxacin",
    "levofloksasin": "levofloxacin",
    "moksifloksasin": "moxifloxacin",
    "klaritromisin": "clarithromycin",
    "eritromisin": "erythromycin",
    "azitromisin": "azithromycin",
    "flukonazol": "fluconazole",
    "ketokonazol": "ketoconazole",
    "itrakonazol": "itraconazole",
    "vorikonazol": "voriconazole",
    "amitriptilin": "amitriptyline",
    "klonidin": "clonidine",
    "digoksin": "digoxin",
    "furosemid": "furosemide",
    "kaptopril": "captopril",
    "spironolakton": "spironolactone",
    "klozapin": "clozapine",
    "olanzapin": "olanzapine",
    "risperidon": "risperidone",
    "quetiapin": "quetiapine",
    "fenobarbital": "phenobarbital",
    "fenitoin": "phenytoin",
    "karbamazepin": "carbamazepine",
    "asam valproat": "valproic acid",
    "natrium valproat": "valproic acid",
    "sodium valproate": "valproic acid",
    "valproate": "valproic acid",
    "teofilin": "theophylline",
    "siklosporin": "cyclosporine",
    "metotreksat": "methotrexate",
    "kolkisin": "colchicine",
    "glipizid": "glipizide",
    "glibenklamid": "glyburide",
    "gliburid": "glyburide",
    "glimepirid": "glimepiride",
    "metformin": "metformin",
    "simvastatin": "simvastatin",
    "atorvastatin": "atorvastatin",
    "rosuvastatin": "rosuvastatin",
    "pravastatin": "pravastatin",
    "amlodipin": "amlodipine",
    "nifedipin": "nifedipine",
    "diltiazem": "diltiazem",
    "verapamil": "verapamil",
    "propranolol": "propranolol",
    "bisoprolol": "bisoprolol",
    "karvedilol": "carvedilol",
    "omeprazol": "omeprazole",
    "pantoprazol": "pantoprazole",
    "lansoprazol": "lansoprazole",
    "esomeprazol": "esomeprazole",
    "esomeprasol": "esomeprazole",
    "ranitidin": "ranitidine",
    "famotidin": "famotidine",
    "fluoksetin": "fluoxetine",
    "sertralin": "sertraline",
    "paroksetin": "paroxetine",
    "venlafaksin": "venlafaxine",
    "duloksetin": "duloxetine",
    "klomipramin": "clomipramine",
    "haloperidol": "haloperidol",
    "klorpromazin": "chlorpromazine",
    "klopidogrel": "clopidogrel",
    "amiodaron": "amiodarone",
    "alopurinol": "allopurinol",
    "ibuprofen": "ibuprofen",
    "diklofenak": "diclofenac",
    "natrium diklofenak": "diclofenac",
    "kalium diklofenak": "diclofenac",
    "piroksikam": "piroxicam",
    "meloksikam": "meloxicam",
    "selekoksib": "celecoxib",
    "prednison": "prednisone",
    "metilprednisolon": "methylprednisolone",
    "deksametason": "dexamethasone",
    "hidrokortison": "hydrocortisone",
    "levotiroksin": "levothyroxine",
    "kalsium karbonat": "calcium carbonate",
    "kalsium": "calcium",
}

_SALT_NOISE_RE = re.compile(
    r"\b(besylate|besilate|maleate|maleat|hcl|hydrochloride|hidroklorida|"
    r"sodium|natrium|na|calcium|kalsium|potassium|kalium|k|"
    r"trihydrate|trihidrat|dihydrate|dihidrat|monohydrate|monohidrat|anhydrous|"
    r"tartrate|tartrat|succinate|suksinat|fumarate|fumarat|citrate|sitrat|"
    r"mesylate|mesilat|hbr|hydrobromide|acetate|asetat|phosphate|fosfat|"
    r"sulfate|sulfat|hemihydrate|furoate|propionate|valerate|dipropionate|"
    r"setara|dengan|equivalent|to|tiap|mengandung|tablet|kapsul|kaplet|sirup|syrup)\b",
    re.IGNORECASE,
)
_DOSE_RE = re.compile(
    r"(?:(?<=[a-z])|\b)\d+(?:[\.,]\d+)?\s*(?:(?:mg|mcg|g|gr|gram|ml|l|iu|ui|meq)\b|%)",
    re.IGNORECASE,
)
_SPLIT_RE = re.compile(r"[,+;/]|\bdan\b", re.IGNORECASE)


def _norm_piece(text: str) -> str:
    s = text.lower()
    s = _DOSE_RE.sub(" ", s)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = _SALT_NOISE_RE.sub(" ", s)
    s = re.sub(r"[^a-z0-9\s\-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def match_ingredients(
    composition: str,
    product_name: str,
    drug_norms: set[str],
    alias_map: dict[str, str],
    sorted_drug_patterns: list[tuple[str, re.Pattern[str]]],
    kfa_name: str = "",
) -> list[str]:
    """Resolve Indonesian K24 composition/KFA/product text to canonical Drug.norm_name values."""
    matched: list[str] = []
    seen: set[str] = set()

    def _try_add(cand: str) -> None:
        if cand in alias_map:
            cand = alias_map[cand]
        if cand in ID_TO_EN_DRUG:
            cand = ID_TO_EN_DRUG[cand]
        if cand in drug_norms and cand not in seen:
            seen.add(cand)
            matched.append(cand)

    def _scan_text(raw_text: str) -> None:
        for piece in _SPLIT_RE.split(raw_text):
            cleaned = _norm_piece(piece)
            if not cleaned:
                continue
            _try_add(cleaned)
            for id_key, en_val in ID_TO_EN_DRUG.items():
                if re.search(rf"\b{re.escape(id_key)}\b", cleaned):
                    _try_add(en_val)
            for dnorm, pat in sorted_drug_patterns:
                if pat.search(cleaned):
                    _try_add(dnorm)

    for source_text in (composition, kfa_name, product_name):
        if source_text.strip():
            _scan_text(source_text)
            if matched:
                break

    return matched


def ingest_k24_products(
    jsonl_path: Path = DEFAULT_JSONL_PATH,
    db_path: Path = DEFAULT_DB_PATH,
    batch_size: int = 200,
) -> dict[str, Any]:
    if not jsonl_path.exists():
        raise FileNotFoundError(f"Scraped K24 JSONL not found: {jsonl_path}")
    if not db_path.exists():
        raise FileNotFoundError(f"Relate DB not found: {db_path}")

    raw_rows: list[dict[str, Any]] = []
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                raw_rows.append(json.loads(line))

    with relate.connect(str(db_path), read_only=True) as conn:
        drug_norms = {
            str(r["n"]) for r in conn.execute("MATCH (d:Drug) RETURN d.norm_name AS n").fetchall()
        }
        alias_map = {
            str(r["a"]): str(r["t"])
            for r in conn.execute(
                "MATCH (a:DrugAlias)-[:ALIAS_OF]->(d:Drug) RETURN a.norm_name AS a, d.norm_name AS t"
            ).fetchall()
        }

    # Precompile word-boundary patterns longest-first across canonical drugs & multi-char aliases
    pattern_targets: dict[str, str] = {dn: dn for dn in drug_norms}
    for alias, target in alias_map.items():
        if len(alias) >= 4 and alias not in pattern_targets and target in drug_norms:
            pattern_targets[alias] = target
    sorted_terms = sorted(pattern_targets, key=len, reverse=True)
    sorted_patterns = [
        (pattern_targets[term], re.compile(rf"\b{re.escape(term)}\b"))
        for term in sorted_terms
    ]

    matched_records: list[dict[str, Any]] = []
    unmatched_samples: list[dict[str, str]] = []
    unique_drugs_linked: set[str] = set()

    for rec in raw_rows:
        sku = str(rec.get("sku") or "").strip()
        pname = str(rec.get("product_name") or "").strip()
        if not sku or not pname:
            continue
        comp = str(rec.get("composition") or "").strip()
        kfa_name = str(rec.get("kfa_name") or "").strip()
        ings = match_ingredients(comp, pname, drug_norms, alias_map, sorted_patterns, kfa_name=kfa_name)
        if not ings:
            if len(unmatched_samples) < 15:
                unmatched_samples.append({"product_name": pname, "composition": comp})
            continue
        unique_drugs_linked.update(ings)
        matched_records.append(
            {
                "sku": sku,
                "product_name": pname[:180],
                "price_idr": int(rec["price_idr"]) if rec.get("price_idr") is not None else 0,
                "unit": str(rec.get("unit") or "")[:40],
                "availability": str(rec.get("availability") or "")[:30],
                "brand": str(rec.get("brand") or "")[:80],
                "composition": comp[:240],
                "dosage": str(rec.get("dosage") or "")[:240],
                "packaging": str(rec.get("packaging") or "")[:120],
                "indication": str(rec.get("indication") or "")[:240],
                "bpom_reg_no": str(rec.get("bpom_reg_no") or "")[:40],
                "kfa_code": str(rec.get("kfa_code") or "")[:40],
                "is_combination": len(ings) > 1 or ("+" in comp) or ("," in comp),
                "url": str(rec.get("url") or "")[:240],
                "ingredients": ings,
            }
        )

    with relate.connect(str(db_path), read_only=False) as conn:
        conn.execute(
            "CREATE CONSTRAINT lp_sku_uniq IF NOT EXISTS FOR (lp:LocalProduct) REQUIRE lp.sku IS UNIQUE"
        )
        for i in range(0, len(matched_records), batch_size):
            batch = matched_records[i : i + batch_size]
            conn.execute(
                """
                UNWIND $rows AS r
                MERGE (lp:LocalProduct {sku: r.sku})
                SET lp.product_name = r.product_name,
                    lp.price_idr = r.price_idr,
                    lp.unit = r.unit,
                    lp.availability = r.availability,
                    lp.brand = r.brand,
                    lp.composition = r.composition,
                    lp.dosage = r.dosage,
                    lp.packaging = r.packaging,
                    lp.indication = r.indication,
                    lp.bpom_reg_no = r.bpom_reg_no,
                    lp.kfa_code = r.kfa_code,
                    lp.is_combination = r.is_combination,
                    lp.url = r.url
                WITH lp, r
                UNWIND r.ingredients AS ing
                MATCH (d:Drug {norm_name: ing})
                MERGE (lp)-[:CONTAINS_ACTIVE_INGREDIENT]->(d)
                """,
                {"rows": batch},
            )
        conn.commit()
        conn.flush()

    size_bytes = db_path.stat().st_size
    size_mb = round(size_bytes / (1024 * 1024), 2)
    if size_bytes >= MAX_DB_BYTES:
        raise RuntimeError(f"polypharmacy.rl exceeded 50 MB limit ({size_mb} MB)!")

    return {
        "total_scraped": len(raw_rows),
        "matched_products": len(matched_records),
        "unique_drugs_with_k24": len(unique_drugs_linked),
        "db_size_mb": size_mb,
        "unmatched_samples": unmatched_samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest K24Klik products into data/polypharmacy.rl")
    parser.add_argument("--jsonl", default=str(DEFAULT_JSONL_PATH))
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH))
    args = parser.parse_args()
    summary = ingest_k24_products(Path(args.jsonl), Path(args.db_path))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()


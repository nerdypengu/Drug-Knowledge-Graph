"""Layer-3 Pluggable Country Formulary Manager (Indonesia Apotek K24 & US openFDA Drugs@FDA).

Separates country-specific commercial product availability from:
  - Layer 1: Universal DrugBank Biomedical KG (data/polypharmacy.rl)
  - Layer 2: Portable Patient Clinical Graph (data/patients/{patient_id}.rl)

So a patient can move between countries (e.g., ID <-> US) while keeping all
medications, conditions, allergies, eGFR, and prior adverse effects intact.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import relate

_PER_UNIT_RE = re.compile(r"\s*\((?:per|Per)\s+([^)]+)\)\s*$")
_PACK_SUFFIX_RE = re.compile(
    r"\s+(?:(?:\d+\s*(?:Strip|Blister|Dos|Box|Botol|Tube|Sachet|Ampul|Vial|Flexpen|Pen)\b.*)|(?:\d+s))\s*$",
    re.IGNORECASE,
)


def parse_k24_product_name(
    product_name: str,
    unit: str | None = None,
    packaging: str | None = None,
) -> tuple[str, str, str]:
    """Split a K24 product title into (medicine_name, pack_detail, sold_unit)."""
    raw = str(product_name or "").strip()
    m_unit = _PER_UNIT_RE.search(raw)
    sold_unit = (unit or (m_unit.group(1).strip() if m_unit else "Unit")).strip()
    no_unit = _PER_UNIT_RE.sub("", raw).strip()

    m_pack = _PACK_SUFFIX_RE.search(no_unit)
    if m_pack:
        pack_detail = m_pack.group(0).strip()
        medicine_name = no_unit[: m_pack.start()].strip() or no_unit
    else:
        medicine_name = no_unit
        pack_detail = str(packaging or "").strip()
    return medicine_name, pack_detail, sold_unit


def enrich_formulary_sample(sample: dict[str, Any], country: str) -> dict[str, Any]:
    """Add human-readable medicine_name, pack_detail, price_display, and formatted_summary fields."""
    out = dict(sample)
    if country == "ID":
        med_name, pack_detail, sold_unit = parse_k24_product_name(
            out.get("product_name", ""),
            unit=out.get("unit"),
            packaging=out.get("packaging"),
        )
        price = out.get("price_idr")
        if price is not None and int(price) > 0:
            fmt_rp = f"{int(price):,}".replace(",", ".")
            price_display = f"Rp {fmt_rp} per {sold_unit}"
        else:
            price_display = f"Harga per {sold_unit} tidak tersedia"
        pack_part = f" ({pack_detail})" if pack_detail else ""
        avail_part = f" [{out['availability']}]" if out.get("availability") else ""
        out["medicine_name"] = med_name
        out["pack_detail"] = pack_detail
        out["sold_unit"] = sold_unit
        out["price_display"] = price_display
        out["formatted_summary"] = f"{med_name}{pack_part} — {price_display}{avail_part}"
        return out

    if country == "US":
        brand = str(out.get("brand") or out.get("product_name") or "").strip()
        dosage = str(out.get("dosage") or "").strip()
        route = str(out.get("route") or "").strip()
        mstatus = str(out.get("marketing_status") or "FDA").strip()
        app_no = str(out.get("application_number") or "").strip()
        pack_bits = [b for b in (dosage, route) if b]
        pack_detail = " | ".join(pack_bits)
        price_display = f"FDA {mstatus}" + (f" ({app_no})" if app_no else "")
        out["medicine_name"] = brand
        out["pack_detail"] = pack_detail
        out["price_display"] = price_display
        pack_part = f" ({pack_detail})" if pack_detail else ""
        out["formatted_summary"] = f"{brand}{pack_part} — {price_display}"
        return out

    return out

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_KB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_US_FDA_PATH = ROOT_DIR / "data" / "formularies" / "us_fda.rl"

COUNTRY_META: dict[str, dict[str, str]] = {
    "ID": {
        "code": "ID",
        "label": "Indonesia (Apotek K24)",
        "source": "Apotek K24 Indonesia",
    },
    "US": {
        "code": "US",
        "label": "United States (openFDA Drugs@FDA)",
        "source": "openFDA Drugs@FDA",
    },
    "GLOBAL": {
        "code": "GLOBAL",
        "label": "Global (No Country Filter)",
        "source": "Formulary-Agnostic",
    },
}


def normalize_country(country: str | None = None, prefer_k24_available: bool = False) -> str:
    """Normalize country code into 'ID', 'US', or 'GLOBAL'."""
    if country is not None and str(country).strip():
        c = str(country).strip().upper()
        if c in ("ID", "INDONESIA", "K24"):
            return "ID"
        if c in ("US", "USA", "UNITED STATES", "FDA", "OPENFDA"):
            return "US"
        if c in ("GLOBAL", "NONE", "ALL", "AGNOSTIC"):
            return "GLOBAL"
        raise ValueError(f"Unsupported country '{country}'. Expected 'ID', 'US', or 'GLOBAL'.")
    return "ID" if prefer_k24_available else "GLOBAL"


def _empty_entry(country: str) -> dict[str, Any]:
    meta = COUNTRY_META.get(country, COUNTRY_META["GLOBAL"])
    return {
        "country": meta["code"],
        "formulary_source": meta["source"],
        "available": False,
        "product_count": 0,
        "lowest_price_idr": None,
        "marketing_statuses": None,
        "samples": [],
        "k24_available": False,
        "k24_product_count": 0,
        "k24_lowest_price_idr": None,
        "k24_samples": [],
    }


def get_country_availability(
    drug_norms: list[str],
    country: str = "ID",
    kb_path: Path | str = DEFAULT_KB_PATH,
    us_db_path: Path | str = DEFAULT_US_FDA_PATH,
) -> dict[str, dict[str, Any]]:
    """Return commercial availability metadata keyed by Drug.norm_name for country 'ID' or 'US'."""
    code = normalize_country(country)
    norms = sorted({str(n).strip().lower() for n in drug_norms if str(n).strip()})
    if not norms or code == "GLOBAL":
        return {}

    out: dict[str, dict[str, Any]] = {}
    if code == "ID":
        with relate.connect(str(kb_path), read_only=True) as conn:
            rows = conn.execute(
                """
                MATCH (lp:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug)
                WHERE d.norm_name IN $cands
                RETURN d.norm_name AS norm_name, lp.product_name AS product_name,
                       lp.price_idr AS price_idr, lp.unit AS unit,
                       lp.availability AS availability, lp.brand AS brand,
                       lp.packaging AS packaging
                ORDER BY lp.price_idr ASC
                """,
                {"cands": norms},
            ).fetchall()
        for r in rows:
            dn = str(r["norm_name"])
            entry = out.get(dn)
            if entry is None:
                entry = _empty_entry("ID")
                entry["available"] = True
                entry["k24_available"] = True
                out[dn] = entry
            entry["product_count"] += 1
            entry["k24_product_count"] += 1
            price = r.get("price_idr")
            if price is not None and price > 0:
                p_int = int(price)
                if entry["lowest_price_idr"] is None or p_int < entry["lowest_price_idr"]:
                    entry["lowest_price_idr"] = p_int
                    entry["k24_lowest_price_idr"] = p_int
            if len(entry["samples"]) < 3:
                sample = enrich_formulary_sample(
                    {
                        "product_name": r["product_name"],
                        "price_idr": price,
                        "unit": r["unit"],
                        "brand": r["brand"],
                        "packaging": r["packaging"],
                        "availability": r["availability"],
                    },
                    country="ID",
                )
                entry["samples"].append(sample)
                entry["k24_samples"].append(sample)
        return out

    us_path = Path(us_db_path)
    if not us_path.exists():
        raise FileNotFoundError(
            f"US openFDA formulary store not found at {us_path}. Run scripts/ingest_us_fda_products.py first."
        )
    with relate.connect(str(us_path), read_only=True) as conn:
        fd_rows = conn.execute(
            """
            MATCH (fd:FormularyDrug)
            WHERE fd.drug_norm IN $cands
            RETURN fd.drug_norm AS norm_name, fd.product_count AS cnt,
                   fd.marketing_statuses AS statuses, fd.routes AS routes,
                   fd.sample_brands AS brands
            """,
            {"cands": norms},
        ).fetchall()
        cp_rows = conn.execute(
            """
            MATCH (cp:CountryProduct)
            WHERE cp.drug_norm IN $cands
            RETURN cp.drug_norm AS norm_name, cp.product_name AS product_name,
                   cp.brand AS brand, cp.dosage AS dosage, cp.route AS route,
                   cp.marketing_status AS marketing_status,
                   cp.application_number AS application_number,
                   cp.sponsor_name AS sponsor_name
            ORDER BY cp.marketing_status DESC, cp.brand ASC
            """,
            {"cands": norms},
        ).fetchall()

    for r in fd_rows:
        dn = str(r["norm_name"])
        entry = _empty_entry("US")
        entry["available"] = True
        entry["product_count"] = int(r["cnt"] or 0)
        entry["marketing_statuses"] = str(r["statuses"] or "")
        out[dn] = entry

    for r in cp_rows:
        dn = str(r["norm_name"])
        entry = out.get(dn)
        if entry is None:
            continue
        if len(entry["samples"]) < 3:
            entry["samples"].append(
                enrich_formulary_sample(
                    {
                        "product_name": r["product_name"],
                        "brand": r["brand"],
                        "dosage": r["dosage"],
                        "route": r["route"],
                        "marketing_status": r["marketing_status"],
                        "application_number": r["application_number"],
                        "sponsor_name": r["sponsor_name"],
                    },
                    country="US",
                )
            )
    return out


def lookup_country_products(
    drug_names: list[str],
    country: str = "ID",
    in_stock_only: bool = True,
    limit: int = 10,
    kb_path: Path | str = DEFAULT_KB_PATH,
    us_db_path: Path | str = DEFAULT_US_FDA_PATH,
) -> dict[str, Any]:
    """Unified product lookup across ID (Apotek K24) and US (openFDA Drugs@FDA)."""
    from patient_graph_manager import PatientGraphManager

    code = normalize_country(country)
    mgr = PatientGraphManager(kb_path=kb_path)
    grounded = mgr.ground_clinical_entities(drugs=[str(d).strip() for d in drug_names if str(d).strip()])
    resolved = grounded["grounded"]["drugs"]
    unresolved = grounded["unresolved"]["drugs"]
    norms = [str(d["norm_name"]) for d in resolved]
    grouped: dict[str, list[dict[str, Any]]] = {str(d["name"]): [] for d in resolved}

    if not norms or code == "GLOBAL":
        return {
            "country": code,
            "formulary_source": COUNTRY_META[code]["source"],
            "resolved": resolved,
            "unresolved": unresolved,
            "total_matched_products": 0,
            "products_by_drug": grouped,
        }

    capped = max(1, min(int(limit), 50))
    if code == "ID":
        stock_clause = "AND lp.availability = 'InStock'" if in_stock_only else ""
        with relate.connect(str(kb_path), read_only=True) as conn:
            rows = conn.execute(
                f"""
                MATCH (lp:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug)
                WHERE d.norm_name IN $norms {stock_clause}
                RETURN d.name AS drug_name, d.norm_name AS norm_name,
                       lp.sku AS sku, lp.product_name AS product_name,
                       lp.price_idr AS price_idr, lp.unit AS unit,
                       lp.availability AS availability, lp.brand AS brand,
                       lp.composition AS composition, lp.dosage AS dosage,
                       lp.packaging AS packaging, lp.bpom_reg_no AS bpom_reg_no,
                       lp.kfa_code AS kfa_code, lp.is_combination AS is_combination,
                       lp.url AS url
                ORDER BY d.name, lp.price_idr ASC
                """,
                {"norms": norms},
            ).fetchall()
    else:
        us_path = Path(us_db_path)
        if not us_path.exists():
            raise FileNotFoundError(f"US openFDA formulary store not found: {us_path}")
        with relate.connect(str(us_path), read_only=True) as conn:
            rows = conn.execute(
                """
                MATCH (cp:CountryProduct)
                WHERE cp.drug_norm IN $norms
                RETURN cp.drug_name AS drug_name, cp.drug_norm AS norm_name,
                       cp.sku AS sku, cp.product_name AS product_name,
                       cp.brand AS brand, cp.dosage AS dosage, cp.route AS route,
                       cp.marketing_status AS marketing_status,
                       cp.application_number AS application_number,
                       cp.sponsor_name AS sponsor_name,
                       cp.is_combination AS is_combination
                ORDER BY cp.drug_name, cp.is_combination ASC, cp.marketing_status DESC, cp.brand ASC
                """,
                {"norms": norms},
            ).fetchall()

    for r in rows:
        dname = str(r["drug_name"])
        bucket = grouped.setdefault(dname, [])
        if len(bucket) < capped:
            item = enrich_formulary_sample(dict(r), country=code)
            item["country"] = code
            bucket.append(item)

    return {
        "country": code,
        "formulary_source": COUNTRY_META[code]["source"],
        "resolved": resolved,
        "unresolved": unresolved,
        "total_matched_products": sum(len(v) for v in grouped.values()),
        "products_by_drug": grouped,
    }


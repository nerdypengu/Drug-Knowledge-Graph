"""3-Layer Cross-Border Portability Validation (ID Apotek K24 <-> US openFDA Drugs@FDA).

Validates the 3-layer federated graph architecture:
  Layer 1: Universal DrugBank Biomedical KG (data/polypharmacy.rl)
  Layer 2: Portable Patient Clinical Graph (data/patients/{patient_id}.rl)
  Layer 3: Pluggable Country Formulary (Indonesia Apotek K24 vs US openFDA Drugs@FDA)

Exports:
  - results/portability_eval.csv
  - results/portability_validation.md
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from formulary_manager import lookup_country_products  # noqa: E402
from patient_graph_manager import PatientGraphManager  # noqa: E402
from regimen_optimizer import RegimenOptimizer  # noqa: E402

ROOT_DIR = _SCRIPTS_DIR.parent
RESULTS_DIR = ROOT_DIR / "results"


def run_portability_validation() -> dict[str, Any]:
    """Run symmetric ID <-> US portability scenarios on portable patient .rl stores."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    scenarios = [
        {
            "scenario_id": "P1_ID_vs_US_Preference",
            "title": "Indonesian AFib+Hypertension+PUD patient (pt_indonesia_01)",
            "patient_id": "pt_indonesia_01",
            "egfr": 52.0,
            "drugs": ["Warfarin", "Simvastatin", "Omeprazole", "Amlodipine"],
            "conditions": ["Atrial Fibrillation", "Hypertension", "Peptic Ulcer Disease"],
            "prior_ades": ["Myopathy"],
            "allergies": [],
        },
        {
            "scenario_id": "P2_ID_to_US_Etoricoxib",
            "title": "Indonesian Etoricoxib patient traveling to the United States",
            "patient_id": "pt_traveler_id_to_us",
            "egfr": 78.0,
            "drugs": ["Warfarin", "Etoricoxib", "Amlodipine"],
            "conditions": ["Atrial Fibrillation", "Hypertension"],
            "prior_ades": [],
            "allergies": [],
        },
        {
            "scenario_id": "P3_US_to_ID_Dexlansoprazole",
            "title": "US Dexlansoprazole patient traveling to Indonesia",
            "patient_id": "pt_traveler_us_to_id",
            "egfr": 80.0,
            "drugs": ["Warfarin", "Dexlansoprazole", "Simvastatin"],
            "conditions": ["Atrial Fibrillation", "GERD"],
            "prior_ades": [],
            "allergies": [],
        },
    ]

    csv_rows: list[dict[str, Any]] = []
    checks_passed = 0
    total_checks = 0

    with tempfile.TemporaryDirectory(prefix="relate_portability_") as tmp:
        pdir = Path(tmp)
        mgr = PatientGraphManager(patients_dir=pdir)
        opt = RegimenOptimizer(patients_dir=pdir)

        for sc in scenarios:
            mgr.create_or_load_patient(sc["patient_id"], display_name=sc["title"], egfr=sc["egfr"])
            mgr.upsert_clinical_state(
                patient_id=sc["patient_id"],
                add_drugs=sc["drugs"],
                conditions=sc["conditions"],
                prior_adverse_effects=sc["prior_ades"],
                allergies=sc["allergies"],
            )
            p_file = pdir / f"{sc['patient_id']}.rl"
            p_kb = round(p_file.stat().st_size / 1024.0, 1)

            by_country: dict[str, dict[str, Any]] = {}
            for country in ("ID", "US"):
                res = opt.optimize_regimen(patient_id=sc["patient_id"], country=country, record_audit=False)
                by_country[country] = res
                plan1 = res["pareto_plans"][0] if res["pareto_plans"] else {}
                swaps = plan1.get("swaps") or []
                first_swap = swaps[0] if swaps else None
                sample_prod = ""
                if first_swap and first_swap.get("formulary_samples"):
                    sp = first_swap["formulary_samples"][0]
                    sample_prod = str(sp.get("formatted_summary") or sp.get("product_name") or "")

                csv_rows.append(
                    {
                        "scenario_id": sc["scenario_id"],
                        "patient_id": sc["patient_id"],
                        "patient_store_kb": p_kb,
                        "country": country,
                        "formulary_source": res["formulary_source"],
                        "unavailable_drugs": "; ".join(x["name"] for x in res["unavailable_in_country"]) or "None",
                        "baseline_conflicts": res["baseline"]["conflict_count"],
                        "recommended_plan": plan1.get("budget_label", "keep"),
                        "recommended_swap": (
                            f"{first_swap['from_drug']} -> {first_swap['to_drug']}" if first_swap else "Keep current regimen"
                        ),
                        "swap_locally_available": first_swap["formulary_available"] if first_swap else True,
                        "sample_local_product": sample_prod,
                        "risk_reduction_pct": plan1.get("risk_reduction_pct", 0.0),
                        "swap_reason": first_swap["reason"] if first_swap else "All active drugs marketed & optimal",
                    }
                )

            # Behavioral assertions validating cross-border adaptation on identical patient .rl files
            total_checks += 1
            if sc["scenario_id"] == "P1_ID_vs_US_Preference":
                s_id = by_country["ID"]["pareto_plans"][0]["swaps"][0]
                s_us = by_country["US"]["pareto_plans"][0]["swaps"][0]
                assert s_id["to_drug"] == "Atorvastatin" and s_id["formulary_available"]
                assert s_us["to_drug"] == "Dexlansoprazole" and s_us["formulary_available"]
                checks_passed += 1
            elif sc["scenario_id"] == "P2_ID_to_US_Etoricoxib":
                assert [x["norm_name"] for x in by_country["ID"]["unavailable_in_country"]] == []
                assert [x["norm_name"] for x in by_country["US"]["unavailable_in_country"]] == ["etoricoxib"]
                s_us = by_country["US"]["pareto_plans"][0]["swaps"][0]
                assert s_us["from_norm"] == "etoricoxib" and s_us["formulary_available"]
                checks_passed += 1
            elif sc["scenario_id"] == "P3_US_to_ID_Dexlansoprazole":
                assert [x["norm_name"] for x in by_country["US"]["unavailable_in_country"]] == []
                assert [x["norm_name"] for x in by_country["ID"]["unavailable_in_country"]] == ["dexlansoprazole"]
                s_id = by_country["ID"]["pareto_plans"][0]["swaps"][0]
                assert s_id["from_norm"] == "dexlansoprazole" and s_id["formulary_available"]
                checks_passed += 1

    # Also verify unified product lookup across ID and US
    us_lkp = lookup_country_products(["Dexlansoprazole", "Etoricoxib", "Atorvastatin"], country="US", limit=2)
    id_lkp = lookup_country_products(["Dexlansoprazole", "Etoricoxib", "Atorvastatin"], country="ID", limit=2)
    assert len(us_lkp["products_by_drug"]["Dexlansoprazole"]) > 0
    assert len(us_lkp["products_by_drug"]["Etoricoxib"]) == 0
    assert len(id_lkp["products_by_drug"]["Dexlansoprazole"]) == 0
    assert len(id_lkp["products_by_drug"]["Etoricoxib"]) > 0

    csv_path = RESULTS_DIR / "portability_eval.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(csv_rows[0].keys()))
        w.writeheader()
        w.writerows(csv_rows)

    md_lines = [
        "# 3-Layer Cross-Border Portability Validation (Indonesia K24 <-> US openFDA)",
        f"- **Portability checks passed:** **{checks_passed}/{total_checks}**",
        "- **Architecture:** Layer 1 (`data/polypharmacy.rl` DrugBank KG) + Layer 2 (Portable `patient_id.rl`) + Layer 3 (`ID` Apotek K24 / `US` `data/formularies/us_fda.rl`)",
        "",
        "| Scenario | Country | Portable File Size | Unavailable Locally | Recommended 1-Swap | Local Sample Product | Risk Reduction |",
        "| :--- | :---: | ---: | :--- | :--- | :--- | ---: |",
    ]
    for r in csv_rows:
        md_lines.append(
            f"| {r['scenario_id']} | {r['country']} | {r['patient_store_kb']} KB | {r['unavailable_drugs']} | "
            f"{r['recommended_swap']} | {r['sample_local_product'] or '-'} | {r['risk_reduction_pct']}% |"
        )
    md_path = RESULTS_DIR / "portability_validation.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return {
        "checks_passed": checks_passed,
        "total_checks": total_checks,
        "csv_path": str(csv_path),
        "md_path": str(md_path),
        "rows": csv_rows,
    }


def main() -> None:
    out = run_portability_validation()
    print(Path(out["md_path"]).read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()


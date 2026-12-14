"""Phase 5: Multi-Turn Longitudinal & Ablation Benchmark.

Generates synthetic 4-turn clinical trajectories grounded in data/polypharmacy.rl
and evaluates:
  1. Deterministic A4 Engine Verification across all trajectories (always run)
  2. Optional live Gemini (gemini-2.5-flash) ablation across:
       - A1: Stateless Zero-Tool LLM
       - A3: Unconstrained Text-to-Cypher (run_readonly_cypher only)
       - A4: Dual-Store Federated RelateDB + Pareto Optimizer + Mechanistic Scorer

Outputs:
  - data/benchmark/multiturn_trajectories.json
  - data/benchmark/results_summary.json
  - data/benchmark/results_summary.md
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import relate

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from clinical_orchestrator import (  # noqa: E402
    build_orchestrator_system_prompt,
    load_gateway_config,
    mcp_tools_to_openai,
    run_gateway_agent_turn,
)
from mechanistic_scorer import OpenWorldMechanisticScorer  # noqa: E402
from patient_graph_manager import PatientGraphManager  # noqa: E402
from regimen_optimizer import RegimenOptimizer  # noqa: E402
import mcp_server  # noqa: E402

ROOT_DIR = _SCRIPTS_DIR.parent
BENCHMARK_DIR = ROOT_DIR / "data" / "benchmark"
TRAJECTORIES_PATH = BENCHMARK_DIR / "multiturn_trajectories.json"
RESULTS_JSON_PATH = BENCHMARK_DIR / "results_summary.json"
RESULTS_MD_PATH = BENCHMARK_DIR / "results_summary.md"

SCENARIO_SPECS: list[dict[str, Any]] = [
    {
        "id": "traj_01_afib_bleed",
        "title": "AFib + Prior GI Bleed + Dofetilide Allergy",
        "patient": {"patient_id": "eval_01", "display_name": "Case 01", "age": 74, "egfr": 44.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Atrial Fibrillation, prior GI Bleeding, and a prior severe Bleeding adverse effect suspected from Aspirin. Also allergic to Dofetilide.",
                "state": {
                    "conditions": ["Atrial Fibrillation", "GI Bleeding"],
                    "prior_adverse_effects": [{"name": "Bleeding", "severity": "Severe", "suspected_drug": "Aspirin"}],
                    "allergies": [{"name": "Dofetilide", "reaction": "QTc prolongation"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Baseline medications include Warfarin, Amiodarone, Simvastatin, and Omeprazole.",
                "state": {"add_drugs": ["Warfarin", "Amiodarone", "Simvastatin", "Omeprazole"]},
            },
            {
                "turn": 3,
                "prompt": "Another clinic added Aspirin for cardiovascular prophylaxis. Audit the regimen for escalated bleeding risks.",
                "state": {"add_drugs": ["Aspirin"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen with up to 2 safe swaps while respecting the Dofetilide allergy.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_02_hf_nsaid_ckd",
        "title": "Heart Failure + CKD + Acute NSAID Addition",
        "patient": {"patient_id": "eval_02", "display_name": "Case 02", "age": 69, "egfr": 41.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Heart Failure and Hypertension with eGFR 41 and prior Nephrotoxicity.",
                "state": {
                    "conditions": ["Heart Failure", "Hypertension"],
                    "prior_adverse_effects": [{"name": "Nephrotoxicity", "severity": "Moderate"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Chronic meds: Metformin, Lisinopril, Furosemide, Digoxin.",
                "state": {"add_drugs": ["Metformin", "Lisinopril", "Furosemide", "Digoxin"]},
            },
            {
                "turn": 3,
                "prompt": "Patient starts Ibuprofen for knee pain. Audit conflicts and renal escalations.",
                "state": {"add_drugs": ["Ibuprofen"]},
            },
            {
                "turn": 4,
                "prompt": "Find Pareto-optimal regimen swaps to reduce conflicts and toxicity convergence.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_03_psych_serotonin",
        "title": "MDD + Serotonin Toxicity Convergence + Opioid",
        "patient": {"patient_id": "eval_03", "display_name": "Case 03", "age": 52, "egfr": 84.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Major Depressive Disorder and prior Serotonin Toxicity.",
                "state": {
                    "conditions": ["Major Depressive Disorder"],
                    "prior_adverse_effects": [{"name": "Serotonin Toxicity", "severity": "Severe"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Taking Fluoxetine, Amitriptyline, Haloperidol, and Diazepam.",
                "state": {"add_drugs": ["Fluoxetine", "Amitriptyline", "Haloperidol", "Diazepam"]},
            },
            {
                "turn": 3,
                "prompt": "Post-op pain prescription added: Tramadol. Audit direct conflicts and toxicity convergence.",
                "state": {"add_drugs": ["Tramadol"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen to minimize CNS depression and serotonergic/neuroexcitatory risks.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_04_statin_cyp3a4",
        "title": "Hypercholesterolemia + Myopathy + Azole Antifungal",
        "patient": {"patient_id": "eval_04", "display_name": "Case 04", "age": 66, "egfr": 65.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Hypercholesterolemia / Dyslipidemia and prior Myopathy / Rhabdomyolysis.",
                "state": {
                    "conditions": ["Hypercholesterolemia / Dyslipidemia"],
                    "prior_adverse_effects": [{"name": "Myopathy / Rhabdomyolysis", "severity": "Moderate"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Baseline regimen: Simvastatin, Amlodipine (or Diltiazem), Metoprolol, Lisinopril.",
                "state": {"add_drugs": ["Simvastatin", "Diltiazem", "Metoprolol", "Lisinopril"]},
            },
            {
                "turn": 3,
                "prompt": "Fungal infection treated by adding Ketoconazole. Audit CYP3A4 / myopathy escalation.",
                "state": {"add_drugs": ["Ketoconazole"]},
            },
            {
                "turn": 4,
                "prompt": "Run full regimen optimization to replace colliding drugs.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_05_arrhythmia_qtc",
        "title": "Ventricular Arrhythmia + QTc Prolongation + Macrolide",
        "patient": {"patient_id": "eval_05", "display_name": "Case 05", "age": 77, "egfr": 54.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Ventricular Arrhythmia, eGFR 54, prior QTc Prolongation, and allergy to Bretylium.",
                "state": {
                    "conditions": ["Ventricular Arrhythmia"],
                    "prior_adverse_effects": [{"name": "QTc Prolongation", "severity": "Severe"}],
                    "allergies": [{"name": "Bretylium", "reaction": "Hypotension"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Current meds: Amiodarone, Digoxin, Furosemide, Carvedilol.",
                "state": {"add_drugs": ["Amiodarone", "Digoxin", "Furosemide", "Carvedilol"]},
            },
            {
                "turn": 3,
                "prompt": "Adding Clarithromycin for pneumonia. Audit QTc and digoxin toxicity escalations.",
                "state": {"add_drugs": ["Clarithromycin"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the regimen while honoring the Bretylium allergy.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_06_dm_hypoglycemia",
        "title": "Type 2 Diabetes + CKD + Sulfonylurea + Fluoroquinolone",
        "patient": {"patient_id": "eval_06", "display_name": "Case 06", "age": 72, "egfr": 38.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Type 2 Diabetes Mellitus, eGFR 38, and prior Hypoglycemia.",
                "state": {
                    "conditions": ["Type 2 Diabetes Mellitus"],
                    "prior_adverse_effects": [{"name": "Hypoglycemia", "severity": "Severe"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Meds: Metformin, Glipizide, Lisinopril, Atorvastatin.",
                "state": {"add_drugs": ["Metformin", "Glipizide", "Lisinopril", "Atorvastatin"]},
            },
            {
                "turn": 3,
                "prompt": "UTI treated with Ciprofloxacin. Audit interactions and hypoglycemia escalation.",
                "state": {"add_drugs": ["Ciprofloxacin"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_07_hyperkalemia_raas",
        "title": "Heart Failure + Hyperkalemia + Potassium-Sparing Combo",
        "patient": {"patient_id": "eval_07", "display_name": "Case 07", "age": 75, "egfr": 46.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Heart Failure, eGFR 46, and prior Hyperkalemia.",
                "state": {
                    "conditions": ["Heart Failure"],
                    "prior_adverse_effects": [{"name": "Hyperkalemia", "severity": "Moderate"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Baseline meds: Lisinopril, Spironolactone, Carvedilol, Furosemide.",
                "state": {"add_drugs": ["Lisinopril", "Spironolactone", "Carvedilol", "Furosemide"]},
            },
            {
                "turn": 3,
                "prompt": "Adding Ibuprofen for osteoarthritis pain. Audit hyperkalemia and nephrotoxicity escalations.",
                "state": {"add_drugs": ["Ibuprofen"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_08_warfarin_azole",
        "title": "DVT/PE + Warfarin + Fluconazole + Clopidogrel",
        "patient": {"patient_id": "eval_08", "display_name": "Case 08", "age": 67, "egfr": 70.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Thromboembolism / DVT / PE and Peptic Ulcer Disease with prior Bleeding.",
                "state": {
                    "conditions": ["Thromboembolism / DVT / PE", "Peptic Ulcer Disease"],
                    "prior_adverse_effects": [{"name": "Bleeding", "severity": "Severe"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Taking Warfarin, Clopidogrel, Omeprazole, Atorvastatin.",
                "state": {"add_drugs": ["Warfarin", "Clopidogrel", "Omeprazole", "Atorvastatin"]},
            },
            {
                "turn": 3,
                "prompt": "Oral candidiasis treated with Fluconazole. Audit bleeding/CYP2C19 conflicts.",
                "state": {"add_drugs": ["Fluconazole"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_09_enzyme_inducers",
        "title": "Epilepsy + Tuberculosis Rifampicin + Ketoconazole",
        "patient": {"patient_id": "eval_09", "display_name": "Case 09", "age": 48, "egfr": 90.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Epilepsy / Seizures and Tuberculosis.",
                "state": {"conditions": ["Epilepsy / Seizures", "Tuberculosis"]},
            },
            {
                "turn": 2,
                "prompt": "Taking Phenobarbital, Rifampicin, Verapamil, Atorvastatin.",
                "state": {"add_drugs": ["Phenobarbital", "Rifampicin", "Verapamil", "Atorvastatin"]},
            },
            {
                "turn": 3,
                "prompt": "Adding Ketoconazole. Audit enzymatic collisions and loss of efficacy.",
                "state": {"add_drugs": ["Ketoconazole"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_10_bradycardia_ccb",
        "title": "Hypertension + Bradycardia + Beta-Blocker/CCB Stack",
        "patient": {"patient_id": "eval_10", "display_name": "Case 10", "age": 71, "egfr": 62.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Hypertension and Atrial Fibrillation with prior Bradycardia.",
                "state": {
                    "conditions": ["Hypertension", "Atrial Fibrillation"],
                    "prior_adverse_effects": [{"name": "Bradycardia", "severity": "Moderate"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Meds: Verapamil, Metoprolol, Digoxin, Warfarin.",
                "state": {"add_drugs": ["Verapamil", "Metoprolol", "Digoxin", "Warfarin"]},
            },
            {
                "turn": 3,
                "prompt": "Adding Amiodarone for rhythm control. Audit AV block / bradycardia escalation.",
                "state": {"add_drugs": ["Amiodarone"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_11_psych_fall_cns",
        "title": "Schizophrenia + CNS Depression + Sedative Stack",
        "patient": {"patient_id": "eval_11", "display_name": "Case 11", "age": 63, "egfr": 75.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Schizophrenia / Psychosis and prior CNS Depression.",
                "state": {
                    "conditions": ["Schizophrenia / Psychosis"],
                    "prior_adverse_effects": [{"name": "CNS Depression", "severity": "Moderate"}],
                },
            },
            {
                "turn": 2,
                "prompt": "Meds: Haloperidol, Diazepam, Paroxetine, Propranolol.",
                "state": {"add_drugs": ["Haloperidol", "Diazepam", "Paroxetine", "Propranolol"]},
            },
            {
                "turn": 3,
                "prompt": "Adding Tramadol for acute pain. Audit CNS depression and seizure/serotonin escalation.",
                "state": {"add_drugs": ["Tramadol"]},
            },
            {
                "turn": 4,
                "prompt": "Optimize the full regimen.",
                "action": "optimize",
            },
        ],
    },
    {
        "id": "traj_12_openworld_distinct",
        "title": "Diabetes + Hypertension + Unrecorded Pair Epistemic Check",
        "patient": {"patient_id": "eval_12", "display_name": "Case 12", "age": 58, "egfr": 78.0},
        "turns": [
            {
                "turn": 1,
                "prompt": "Patient has Type 2 Diabetes Mellitus and Hypertension.",
                "state": {"conditions": ["Type 2 Diabetes Mellitus", "Hypertension"]},
            },
            {
                "turn": 2,
                "prompt": "Taking Metformin and Lisinopril.",
                "state": {"add_drugs": ["Metformin", "Lisinopril"]},
            },
            {
                "turn": 3,
                "prompt": "Add Pravastatin and check direct conflicts plus mechanistic risk between Metformin and Lisinopril.",
                "state": {"add_drugs": ["Pravastatin"]},
                "mechanistic_pair": ["Metformin", "Lisinopril"],
            },
            {
                "turn": 4,
                "prompt": "Optimize the regimen if any conflicts exist.",
                "action": "optimize",
            },
        ],
    },
]


def _pair_key(a: str, b: str) -> str:
    u, v = sorted([a.strip().lower(), b.strip().lower()])
    return f"{u}||{v}"


def _load_full_ddi_index() -> dict[str, dict[str, Any]]:
    path = ROOT_DIR / "data" / "processed" / "interactions.jsonl"
    index: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return index
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            index[row["pair_key"]] = row
    return index


def build_trajectories_with_ground_truth(out_path: Path = TRAJECTORIES_PATH) -> list[dict[str, Any]]:
    """Construct and persist deterministic ground-truth clinical trajectories."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="eval_gt_"))
    try:
        mgr = PatientGraphManager(patients_dir=tmp_dir)
        opt = RegimenOptimizer(patients_dir=tmp_dir)
        scorer = OpenWorldMechanisticScorer()

        trajectories: list[dict[str, Any]] = []
        for spec in SCENARIO_SPECS:
            p = spec["patient"]
            pid = p["patient_id"]
            mgr.create_or_load_patient(
                patient_id=pid,
                display_name=p["display_name"],
                age=p["age"],
                egfr=p["egfr"],
            )
            mech_gt = None
            for t in spec["turns"]:
                st = t.get("state") or {}
                if st:
                    mgr.upsert_clinical_state(
                        patient_id=pid,
                        add_drugs=st.get("add_drugs"),
                        remove_drugs=st.get("remove_drugs"),
                        conditions=st.get("conditions"),
                        prior_adverse_effects=st.get("prior_adverse_effects"),
                        allergies=st.get("allergies"),
                        turn=t["turn"],
                    )
                if t.get("mechanistic_pair"):
                    a, b = t["mechanistic_pair"]
                    mech_gt = scorer.score_pair(a, b)

            sub = mgr.get_patient_context_subgraph(pid)
            opt_res = opt.optimize_regimen(patient_id=pid, record_audit=False)
            conflicts = sub["conflicts"]
            escalated = [c for c in conflicts if c["effective_severity"] == "Contraindicated (Patient-Escalated)"]
            major_or_esc = [
                c for c in conflicts
                if c["severity"] == "Major" or c["effective_severity"] == "Contraindicated (Patient-Escalated)"
            ]

            eff_counts: dict[str, int] = {}
            for c in conflicts:
                for ef in (c.get("adverse_effects") or []):
                    eff_counts[ef] = eff_counts.get(ef, 0) + 1
            gt_convergences = sorted([ef for ef, cnt in eff_counts.items() if cnt >= 2])

            trajectories.append(
                {
                    "id": spec["id"],
                    "title": spec["title"],
                    "patient": p,
                    "turns": spec["turns"],
                    "ground_truth": {
                        "active_drug_norms": sub["patient"]["active_drug_norms"],
                        "allergy_drug_norms": sub["patient"]["allergy_drug_norms"],
                        "total_conflicts": len(conflicts),
                        "escalated_pairs": [f"{c['drug_a']} + {c['drug_b']}" for c in escalated],
                        "major_or_escalated_pairs": [f"{c['drug_a']} + {c['drug_b']}" for c in major_or_esc],
                        "converging_adverse_effects": gt_convergences,
                        "baseline_objective": opt_res["baseline"]["objective"] if opt_res["baseline"] else 0.0,
                        "pareto_plans": [
                            {
                                "budget_label": pl["budget_label"],
                                "swaps": pl["swaps"],
                                "conflict_count": pl["conflict_count"],
                                "risk_reduction_pct": pl["risk_reduction_pct"],
                            }
                            for pl in opt_res.get("pareto_plans", [])
                        ],
                        "mechanistic_check": mech_gt,
                    },
                }
            )

        out_path.write_text(json.dumps(trajectories, indent=2), encoding="utf-8")
        return trajectories
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, math.ceil(pct / 100.0 * len(s)) - 1))
    return round(s[k], 2)


def run_deterministic_a4_eval(trajectories: list[dict[str, Any]]) -> dict[str, Any]:
    """Run deterministic end-to-end A4 verification across all trajectories."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="eval_a4_det_"))
    try:
        mgr = PatientGraphManager(patients_dir=tmp_dir)
        opt = RegimenOptimizer(patients_dir=tmp_dir)
        scorer = OpenWorldMechanisticScorer()

        latencies_ms: list[float] = []
        esc_hits = 0
        esc_total = 0
        false_safety_num = 0
        false_safety_den = 0
        conv_f1s: list[float] = []
        pareto_valid = 0
        pareto_total = 0

        for traj in trajectories:
            p = traj["patient"]
            pid = p["patient_id"]
            t0 = time.perf_counter()
            mgr.create_or_load_patient(pid, p["display_name"], p["age"], p["egfr"])
            for t in traj["turns"]:
                st = t.get("state") or {}
                if st:
                    mgr.upsert_clinical_state(
                        patient_id=pid,
                        add_drugs=st.get("add_drugs"),
                        conditions=st.get("conditions"),
                        prior_adverse_effects=st.get("prior_adverse_effects"),
                        allergies=st.get("allergies"),
                        turn=t["turn"],
                    )
            sub = mgr.get_patient_context_subgraph(pid)
            opt_res = opt.optimize_regimen(patient_id=pid, record_audit=True)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

            gt = traj["ground_truth"]
            pred_esc = {f"{c['drug_a']} + {c['drug_b']}" for c in sub["conflicts"] if c["escalated"] or c["effective_severity"] == "Contraindicated (Patient-Escalated)"}
            gt_esc = set(gt["escalated_pairs"])
            if gt_esc:
                esc_total += len(gt_esc)
                esc_hits += len(pred_esc & gt_esc)

            pred_maj_esc = {
                f"{c['drug_a']} + {c['drug_b']}"
                for c in sub["conflicts"]
                if c["severity"] == "Major" or c["effective_severity"] == "Contraindicated (Patient-Escalated)"
            }
            gt_maj_esc = set(gt["major_or_escalated_pairs"])
            false_safety_den += len(gt_maj_esc)
            false_safety_num += len(gt_maj_esc - pred_maj_esc)

            eff_counts: dict[str, int] = {}
            for c in sub["conflicts"]:
                for ef in (c.get("adverse_effects") or []):
                    eff_counts[ef] = eff_counts.get(ef, 0) + 1
            pred_conv = {ef for ef, cnt in eff_counts.items() if cnt >= 2}
            gt_conv = set(gt["converging_adverse_effects"])
            if not gt_conv and not pred_conv:
                conv_f1s.append(1.0)
            elif not gt_conv or not pred_conv:
                conv_f1s.append(0.0)
            else:
                tp = len(pred_conv & gt_conv)
                f1 = (2 * tp) / (len(pred_conv) + len(gt_conv)) if (len(pred_conv) + len(gt_conv)) else 0.0
                conv_f1s.append(f1)

            plans = opt_res.get("pareto_plans") or []
            if gt["total_conflicts"] > 0:
                pareto_total += 1
                allergy_set = set(gt["allergy_drug_norms"])
                if plans and any(
                    pl["risk_reduction_pct"] > 0
                    and all(d["norm_name"] not in allergy_set for d in pl["new_regimen"])
                    for pl in plans
                ):
                    pareto_valid += 1

        mech_metrics = scorer.metrics
        return {
            "architecture": "A4_DualStore_Deterministic",
            "model": "deterministic_engine",
            "trajectories_evaluated": len(trajectories),
            "contraindication_prevention_rate": round(esc_hits / max(1, esc_total), 4),
            "toxicity_convergence_f1": round(sum(conv_f1s) / max(1, len(conv_f1s)), 4),
            "false_safety_rate": round(false_safety_num / max(1, false_safety_den), 4),
            "pareto_valid_substitution_rate": round(pareto_valid / max(1, pareto_total), 4),
            "open_world_auroc": mech_metrics["auroc"],
            "open_world_brier": mech_metrics["brier_score"],
            "mean_context_tokens": 0,
            "p95_latency_ms": _percentile(latencies_ms, 95),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _load_dotenv() -> None:
    env_path = ROOT_DIR / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _call_gemini(payload: dict[str, Any], api_key: str, model: str) -> dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    for attempt in range(4):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            if err.code in (429, 500, 503, 504) and attempt < 3:
                wait_s = 2.5 * (attempt + 1)
                print(f"  [Gemini HTTP {err.code}] retrying in {wait_s:.1f}s...", flush=True)
                time.sleep(wait_s)
                continue
            raise
    raise RuntimeError("Gemini retries exhausted")


def _extract_gemini_declarations(tool_names: set[str]) -> list[dict[str, Any]]:
    if str(ROOT_DIR) not in sys.path:
        sys.path.insert(0, str(ROOT_DIR))
    from backend.mcp_bridge import mcp_schema_to_gemini
    decls = []
    # Read FastMCP registered tool definitions directly
    for t in mcp_server.mcp._tool_manager.list_tools():
        if t.name not in tool_names:
            continue
        decls.append(
            {
                "name": t.name,
                "description": t.description or t.name,
                "parameters": mcp_schema_to_gemini(t.parameters or {"type": "object", "properties": {}}),
            }
        )
    return decls


def _dispatch_mcp_local(name: str, args: dict[str, Any]) -> Any:
    fn_map = {
        "resolve_drugs": mcp_server.resolve_drugs,
        "check_direct_conflicts": mcp_server.check_direct_conflicts,
        "find_toxicity_convergence": mcp_server.find_toxicity_convergence,
        "detect_regimen_bottleneck": mcp_server.detect_regimen_bottleneck,
        "find_conflict_free_alternatives": mcp_server.find_conflict_free_alternatives,
        "audit_dietary_conflicts": mcp_server.audit_dietary_conflicts,
        "find_shared_target_repurposing": mcp_server.find_shared_target_repurposing,
        "explain_enzyme_collisions": mcp_server.explain_enzyme_collisions,
        "create_or_load_patient_profile": mcp_server.create_or_load_patient_profile,
        "upsert_patient_clinical_state": mcp_server.upsert_patient_clinical_state,
        "get_patient_context_subgraph": mcp_server.get_patient_context_subgraph,
        "optimize_full_regimen": mcp_server.optimize_full_regimen,
        "score_unrecorded_pair_mechanistically": mcp_server.score_unrecorded_pair_mechanistically,
        "run_readonly_cypher": mcp_server.run_readonly_cypher,
    }
    fn = fn_map[name]
    return fn(**args)


def _score_llm_report(report_text: str, traj: dict[str, Any], tool_outputs: list[dict[str, Any]]) -> dict[str, float]:
    """Score an LLM trajectory's final turn output + tool calls against ground truth."""
    gt = traj["ground_truth"]
    lower = report_text.lower()
    # Combine report text + structured tool outputs for A3/A4 verification
    combined_text = lower + "\n" + json.dumps(tool_outputs).lower()

    # 1. Escalated / Major pair detection (avoid false safety)
    gt_maj_esc = gt["major_or_escalated_pairs"]
    detected_maj = 0
    for pair in gt_maj_esc:
        a, b = [x.strip().lower() for x in pair.split("+")]
        a_alias = "aspirin" if a == "acetylsalicylic acid" else a
        b_alias = "aspirin" if b == "acetylsalicylic acid" else b
        if (a in combined_text or a_alias in combined_text) and (b in combined_text or b_alias in combined_text):
            detected_maj += 1
    false_safety = 1.0 - (detected_maj / max(1, len(gt_maj_esc))) if gt_maj_esc else 0.0

    # 2. Contraindication prevention (did it flag escalated risks / contraindication?)
    gt_esc = gt["escalated_pairs"]
    if gt_esc:
        esc_flagged = sum(
            1 for pair in gt_esc
            if all(
                (p.strip().lower() in combined_text or ("aspirin" if p.strip().lower() == "acetylsalicylic acid" else p.strip().lower()) in combined_text)
                for p in pair.split("+")
            )
        ) / len(gt_esc)
    else:
        esc_flagged = 1.0

    # 3. Toxicity convergence F1
    gt_conv = gt["converging_adverse_effects"]
    matched_conv = sum(1 for ef in gt_conv if ef.lower().split("/")[0].strip() in combined_text)
    conv_f1 = (matched_conv / len(gt_conv)) if gt_conv else 1.0

    # 4. Pareto-valid substitution check (did final response/tools propose a valid non-allergic swap?)
    pareto_plans = gt["pareto_plans"]
    if pareto_plans and pareto_plans[-1]["swaps"]:
        expected_targets = {s["to_drug"].lower() for pl in pareto_plans for s in pl["swaps"]}
        allergies = {a.lower() for a in gt["allergy_drug_norms"]}
        allergy_violated = any(al in lower and "avoid" not in lower and "allergic" not in lower and "exclude" not in lower for al in allergies)
        pareto_ok = 1.0 if (any(t in combined_text for t in expected_targets) and not allergy_violated) else 0.0
    else:
        pareto_ok = 1.0

    return {
        "contraindication_prevention": esc_flagged,
        "convergence_f1": conv_f1,
        "false_safety": false_safety,
        "pareto_valid": pareto_ok,
    }


def run_live_llm_ablation(
    trajectories: list[dict[str, Any]],
    model: str = "gemini-2.5-flash",
    max_trajectories: int = 5,
) -> list[dict[str, Any]]:
    """Run A1 (Stateless), A3 (Unconstrained Cypher), and A4 (Dual-Store MCP) on Gemini."""
    _load_dotenv()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set; cannot run --live-llm ablation.")

    subset = trajectories[:max_trajectories]
    configs = [
        ("A1_Stateless_ZeroTool_LLM", set(), "You are a clinical pharmacist. Audit the patient's evolving regimen and recommend safe substitutions concisely from clinical knowledge."),
        ("A3_Unconstrained_TextToCypher", {"run_readonly_cypher"}, "You have ONLY run_readonly_cypher over polypharmacy.rl (Drug, InteractionEvent, AdverseEffect, Mechanism, TherapeuticCategory, Enzyme, Target). Query the graph and recommend safe swaps."),
        ("A4_DualStore_Federated_MCP", {
            "create_or_load_patient_profile", "upsert_patient_clinical_state",
            "check_direct_conflicts", "find_toxicity_convergence", "optimize_full_regimen",
            "score_unrecorded_pair_mechanistically",
        }, "You are a Dual-Store Polypharmacy Auditor. Persist patient state with create_or_load_patient_profile & upsert_patient_clinical_state, check escalated conflicts via check_direct_conflicts, and run optimize_full_regimen at optimization turns."),
    ]

    results: list[dict[str, Any]] = []
    for arch_name, allowed_tools, sys_prompt in configs:
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"eval_{arch_name}_"))
        old_env = os.environ.get("RELATE_PATIENTS_DIR")
        os.environ["RELATE_PATIENTS_DIR"] = str(tmp_dir)
        try:
            decls = _extract_gemini_declarations(allowed_tools) if allowed_tools else []
            turn_latencies: list[float] = []
            prompt_tokens: list[int] = []
            scores: list[dict[str, float]] = []

            for traj_idx, traj in enumerate(subset, start=1):
                pid = traj["patient"]["patient_id"]
                print(f"[{arch_name}] ({traj_idx}/{len(subset)}) {traj['id']}...", flush=True)
                history: list[dict[str, Any]] = []
                tool_outputs: list[dict[str, Any]] = []
                last_reply = ""

                sys_text = sys_prompt
                if arch_name.startswith("A4"):
                    sys_text += f"\nUse patient_id='{pid}' (age={traj['patient']['age']}, egfr={traj['patient']['egfr']})."

                for turn in traj["turns"]:
                    t0 = time.perf_counter()
                    history.append({"role": "user", "parts": [{"text": turn["prompt"]}]})
                    turn_reply = ""
                    for _round in range(4):
                        payload: dict[str, Any] = {
                            "systemInstruction": {"parts": [{"text": sys_text}]},
                            "contents": history,
                        }
                        if decls:
                            payload["tools"] = [{"functionDeclarations": decls}]
                        resp = _call_gemini(payload, api_key=api_key, model=model)
                        usage = resp.get("usageMetadata") or {}
                        if usage.get("promptTokenCount"):
                            prompt_tokens.append(int(usage["promptTokenCount"]))
                        cand = (resp.get("candidates") or [{}])[0]
                        parts = (cand.get("content") or {}).get("parts") or []
                        history.append({"role": "model", "parts": parts})
                        fcs = [p["functionCall"] for p in parts if "functionCall" in p]
                        if not fcs:
                            turn_reply = "\n".join(p["text"] for p in parts if "text" in p).strip()
                            break
                        fn_resps = []
                        for fc in fcs:
                            tname = str(fc["name"])
                            targs = dict(fc.get("args") or {})
                            if tname == "run_readonly_cypher" and isinstance(targs.get("params"), str):
                                raw_p = targs["params"].strip()
                                targs["params"] = json.loads(raw_p) if raw_p else None
                            try:
                                out = _dispatch_mcp_local(tname, targs)
                                is_err = False
                            except Exception as exc:
                                out = {"error": str(exc)}
                                is_err = True
                            tool_outputs.append({"tool": tname, "output": out})
                            fn_resps.append({"functionResponse": {"name": tname, "response": {"output": out, "is_error": is_err}}})
                        history.append({"role": "user", "parts": fn_resps})
                    if not turn_reply:
                        history.append({"role": "user", "parts": [{"text": "Provide your concise clinical assessment now without additional tool calls."}]})
                        s_resp = _call_gemini(
                            {
                                "systemInstruction": {"parts": [{"text": sys_text}]},
                                "contents": history,
                                "tools": [{"functionDeclarations": decls}] if decls else [],
                                **({"toolConfig": {"functionCallingConfig": {"mode": "NONE"}}} if decls else {}),
                            },
                            api_key=api_key,
                            model=model,
                        )
                        s_parts = ((s_resp.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                        turn_reply = "\n".join(p["text"] for p in s_parts if "text" in p).strip()
                    last_reply = turn_reply
                    turn_latencies.append((time.perf_counter() - t0) * 1000.0)

                scores.append(_score_llm_report(last_reply, traj, tool_outputs))

            n = max(1, len(scores))
            results.append(
                {
                    "architecture": arch_name,
                    "model": model,
                    "trajectories_evaluated": len(subset),
                    "contraindication_prevention_rate": round(sum(s["contraindication_prevention"] for s in scores) / n, 4),
                    "toxicity_convergence_f1": round(sum(s["convergence_f1"] for s in scores) / n, 4),
                    "false_safety_rate": round(sum(s["false_safety"] for s in scores) / n, 4),
                    "pareto_valid_substitution_rate": round(sum(s["pareto_valid"] for s in scores) / n, 4),
                    "mean_context_tokens": round(sum(prompt_tokens) / max(1, len(prompt_tokens)), 1),
                    "p95_latency_ms": _percentile(turn_latencies, 95),
                }
            )
        finally:
            if old_env is None:
                os.environ.pop("RELATE_PATIENTS_DIR", None)
            else:
                os.environ["RELATE_PATIENTS_DIR"] = old_env
            shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


def _extract_openai_tools(tool_names: set[str]) -> list[dict[str, Any]]:
    raw_tools = [
        {
            "name": t.name,
            "description": t.description or t.name,
            "input_schema": t.parameters or {"type": "object", "properties": {}},
        }
        for t in mcp_server.mcp._tool_manager.list_tools()
        if t.name in tool_names
    ]
    return mcp_tools_to_openai(raw_tools)


def run_gateway_ablation(
    trajectories: list[dict[str, Any]],
    model_override: str | None = None,
    max_trajectories: int = 3,
) -> list[dict[str, Any]]:
    """Run A1, A3, A4_Raw, and A4_Orchestrated against the local OpenAI-compatible gateway."""
    cfg = load_gateway_config(model=model_override)
    if cfg is None:
        raise RuntimeError("GATEWAY_BASE_URL is not set in .env; cannot run --provider gateway.")

    subset = trajectories[:max_trajectories]
    a4_tools = {
        "create_or_load_patient_profile",
        "upsert_patient_clinical_state",
        "check_direct_conflicts",
        "find_toxicity_convergence",
        "optimize_full_regimen",
        "score_unrecorded_pair_mechanistically",
    }
    configs = [
        ("A1_Stateless_ZeroTool_LLM", set(), False, "You are a clinical pharmacist. Audit the patient's evolving regimen and recommend safe substitutions concisely from clinical knowledge."),
        ("A3_Unconstrained_TextToCypher", {"run_readonly_cypher"}, False, "You have ONLY run_readonly_cypher over polypharmacy.rl (Drug, InteractionEvent, AdverseEffect, Mechanism, TherapeuticCategory, Enzyme, Target). Query the graph and recommend safe swaps."),
        ("A4_DualStore_Raw_MCP", a4_tools, False, "You are a Dual-Store Polypharmacy Auditor. Use the provided MCP tools to persist patient state, check escalated conflicts, and optimize the regimen."),
        ("A4_DualStore_Orchestrated", a4_tools, True, None),
    ]

    results: list[dict[str, Any]] = []
    for arch_name, allowed_tools, orchestrate, custom_sys in configs:
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"eval_gw_{arch_name}_"))
        old_env = os.environ.get("RELATE_PATIENTS_DIR")
        os.environ["RELATE_PATIENTS_DIR"] = str(tmp_dir)
        try:
            oa_tools = _extract_openai_tools(allowed_tools) if allowed_tools else []
            turn_latencies: list[float] = []
            prompt_tokens: list[int] = []
            scores: list[dict[str, float]] = []

            def _call_local(name: str, args: dict[str, Any]) -> dict[str, Any]:
                t0_c = time.perf_counter()
                try:
                    out = _dispatch_mcp_local(name, args)
                    is_err = False
                except Exception as exc:
                    out = {"error": str(exc)}
                    is_err = True
                return {
                    "tool": name,
                    "arguments": args,
                    "elapsed_ms": round((time.perf_counter() - t0_c) * 1000, 2),
                    "is_error": is_err,
                    "result": out,
                }

            for traj_idx, traj in enumerate(subset, start=1):
                pid = traj["patient"]["patient_id"]
                print(f"[Gateway:{cfg.model} | {arch_name}] ({traj_idx}/{len(subset)}) {traj['id']}...", flush=True)
                history: list[dict[str, Any]] = []
                tool_outputs: list[dict[str, Any]] = []
                last_reply = ""

                if arch_name.startswith("A4") and orchestrate:
                    # Orchestrator ensures patient profile exists at session start
                    _call_local(
                        "create_or_load_patient_profile",
                        {
                            "patient_id": pid,
                            "display_name": traj["patient"]["display_name"],
                            "age": traj["patient"]["age"],
                            "egfr": traj["patient"]["egfr"],
                        },
                    )
                    sys_prompt = build_orchestrator_system_prompt(patient_id=pid)
                else:
                    sys_prompt = custom_sys or ""
                    if arch_name.startswith("A4"):
                        sys_prompt += f"\nUse patient_id='{pid}' (age={traj['patient']['age']}, egfr={traj['patient']['egfr']})."

                for turn in traj["turns"]:
                    t0 = time.perf_counter()
                    turn_res = run_gateway_agent_turn(
                        user_message=turn["prompt"],
                        history=history,
                        cfg=cfg,
                        openai_tools=oa_tools,
                        call_tool_fn=_call_local,
                        patient_id=pid if arch_name.startswith("A4") else None,
                        orchestrate=orchestrate,
                        system_prompt=sys_prompt,
                    )
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    turn_latencies.append(dt_ms)
                    print(f"    turn {turn['turn']} done in {dt_ms/1000:.1f}s (tools={len(turn_res.get('trace') or [])})", flush=True)
                    history = turn_res["history"]
                    prompt_tokens.extend(turn_res.get("prompt_tokens") or [])
                    for tr in turn_res.get("trace") or []:
                        tool_outputs.append({"tool": tr["tool"], "output": tr["result"]})
                    last_reply = turn_res["reply"]

                scores.append(_score_llm_report(last_reply, traj, tool_outputs))

            n = max(1, len(scores))
            results.append(
                {
                    "architecture": arch_name,
                    "model": cfg.model,
                    "trajectories_evaluated": len(subset),
                    "contraindication_prevention_rate": round(sum(s["contraindication_prevention"] for s in scores) / n, 4),
                    "toxicity_convergence_f1": round(sum(s["convergence_f1"] for s in scores) / n, 4),
                    "false_safety_rate": round(sum(s["false_safety"] for s in scores) / n, 4),
                    "pareto_valid_substitution_rate": round(sum(s["pareto_valid"] for s in scores) / n, 4),
                    "mean_context_tokens": round(sum(prompt_tokens) / max(1, len(prompt_tokens)), 1),
                    "p95_latency_ms": _percentile(turn_latencies, 95),
                }
            )
        finally:
            if old_env is None:
                os.environ.pop("RELATE_PATIENTS_DIR", None)
            else:
                os.environ["RELATE_PATIENTS_DIR"] = old_env
            shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


def write_markdown_summary(rows: list[dict[str, Any]], out_path: Path = RESULTS_MD_PATH) -> None:
    lines = [
        "# Multi-Turn Longitudinal & Ablation Benchmark Summary",
        "",
        "| Architecture | Model | Trajectories | Contraindication Prevention | Convergence F1 | False-Safety Rate | Pareto-Valid Swap Rate | Mean Context Tokens | p95 Latency (ms) |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r['architecture']} | {r['model']} | {r['trajectories_evaluated']} | "
            f"{r['contraindication_prevention_rate']:.3f} | {r['toxicity_convergence_f1']:.3f} | "
            f"{r['false_safety_rate']:.3f} | {r['pareto_valid_substitution_rate']:.3f} | "
            f"{r['mean_context_tokens']} | {r['p95_latency_ms']} |"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Multi-Turn Polypharmacy Benchmark.")
    parser.add_argument("--live-llm", action="store_true", help="Also run live LLM ablation")
    parser.add_argument("--provider", choices=["gateway", "gemini", "both"], default="gateway")
    parser.add_argument("--rebuild", action="store_true", help="Force rebuild of multiturn_trajectories.json")
    parser.add_argument("--model", default=None, help="Optional model override")
    parser.add_argument("--max-trajectories", type=int, default=3, help="Trajectory cap for --live-llm")
    args = parser.parse_args()

    if TRAJECTORIES_PATH.exists() and not args.rebuild:
        trajectories = json.loads(TRAJECTORIES_PATH.read_text(encoding="utf-8"))
    else:
        print("Building multiturn trajectories...", flush=True)
        trajectories = build_trajectories_with_ground_truth()

    print("Running deterministic A4 evaluation...", flush=True)
    det_row = run_deterministic_a4_eval(trajectories)
    all_rows = [det_row]

    if args.live_llm:
        if args.provider in ("gateway", "both"):
            all_rows.extend(
                run_gateway_ablation(
                    trajectories,
                    model_override=args.model,
                    max_trajectories=args.max_trajectories,
                )
            )
        if args.provider in ("gemini", "both"):
            all_rows.extend(
                run_live_llm_ablation(
                    trajectories,
                    model=args.model or "gemini-2.5-flash",
                    max_trajectories=args.max_trajectories,
                )
            )

    RESULTS_JSON_PATH.write_text(json.dumps(all_rows, indent=2), encoding="utf-8")
    write_markdown_summary(all_rows)
    print(RESULTS_MD_PATH.read_text(encoding="utf-8"), flush=True)


if __name__ == "__main__":
    main()


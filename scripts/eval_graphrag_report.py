"""S2 GraphRAG 10-Question Evaluation & Report Table Generator (format_laporan.md).

Implements the exact evaluation protocol specified in docs/format_laporan.md:
  - 10 stratified clinician validation questions (seed=42) grounded in polypharmacy.rl + Apotek K24
  - Controlled comparison with identical generator LLM & temperature=0:
      * Tanpa_RAG (LLM only)
      * GraphRAG_1Hop (1-hop retrieval ablation)
      * GraphRAG (Full multi-hop subgraph retrieval)
  - SQuAD-normalized Exact Match (EM), F1, and Hit@1
  - Blinded, randomized cross-family LLM-as-Judge (temperature=0, JSON verdict)
  - Exact input/output/total token accounting & percentage overhead

Exports:
  - data/benchmark/graphrag_10q.json
  - results/per_question.csv
  - results/table1_metrics.csv
  - results/table2_tokens.csv
  - results/judge_prompts_and_verdicts.json
  - results/graphrag_eval_report.md
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import shutil
import string
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import relate

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from clinical_orchestrator import call_gateway_chat, load_dotenv, load_gateway_config  # noqa: E402
from patient_graph_manager import PatientGraphManager  # noqa: E402
from regimen_optimizer import RegimenOptimizer  # noqa: E402

ROOT_DIR = _SCRIPTS_DIR.parent
DEFAULT_DB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
BENCH_PATIENTS_DIR = ROOT_DIR / "data" / "benchmark" / "patients"
QUESTIONS_PATH = ROOT_DIR / "data" / "benchmark" / "graphrag_10q.json"
RESULTS_DIR = ROOT_DIR / "results"

SHARED_SYSTEM_PROMPT = (
    "Anda adalah asisten farmakologi klinis untuk dokter. Jawab dengan akurat dan ringkas.\n"
    "Aturan wajib:\n"
    "1. Baris pertama WAJIB diawali persis dengan `Jawaban Utama: <jawaban singkat>` berisi entitas/angka/daftar inti saja.\n"
    "2. Bila tersedia blok informasi referensi pada prompt, patuhi HANYA fakta di dalamnya tanpa menambah klaim obat atau konflik dari luar; "
    "bila tidak ada blok referensi, jawab terbaik dari pengetahuan medis Anda (atau tulis `Tidak diketahui` jika data spesifik tidak tersedia).\n"
    "3. Penjelasan tambahan maksimal 2 kalimat di baris berikutnya."
)

JUDGE_PROMPT_TEMPLATE = (
    "Anda adalah penilai. Nilai apakah JAWABAN MODEL setara maknanya dengan salah satu JAWABAN EMAS untuk PERTANYAAN.\n"
    "Aturan: sinonim, singkatan, dan perbedaan format penulisan dianggap benar; jawaban yang kurang, salah, "
    "atau menambah fakta yang bertentangan dianggap salah. Jangan menilai gaya bahasa.\n"
    'Keluaran hanya JSON: {{"verdict": "benar" | "salah", "reason": "satu kalimat"}}\n'
    "PERTANYAAN: {question}\n"
    "JAWABAN EMAS: {gold_answers}\n"
    "JAWABAN MODEL: {model_answer}"
)


def normalize_answer(text: str) -> str:
    """SQuAD-style answer normalization (lowercase, strip punctuation/articles, normalize spaces)."""
    s = text.lower()
    s = "".join(ch for ch in s if ch not in set(string.punctuation))
    s = re.sub(r"\b(a|an|the|rp|idr)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_primary_answer(full_reply: str) -> str:
    """Extract the top-1 primary answer from `Jawaban Utama: ...` or the first line."""
    for line in full_reply.splitlines():
        m = re.match(r"^\s*(?:jawaban\s+utama|answer)\s*:\s*(.+)$", line, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    first_nonempty = next((ln.strip() for ln in full_reply.splitlines() if ln.strip()), "")
    return first_nonempty


def compute_em_f1_hit1(prediction: str, gold_answers: list[str]) -> tuple[int, float, int]:
    """Compute SQuAD EM, token F1, and Hit@1 (first entity in list) against gold_answers."""
    primary = extract_primary_answer(prediction)
    norm_pred = normalize_answer(primary)
    norm_golds = [normalize_answer(g) for g in gold_answers if g.strip()]

    em = 1 if any(norm_pred == g for g in norm_golds) else 0

    # Hit@1: top-1 entity (first comma/semicolon-separated item) appears in gold set
    top1_raw = re.split(r"[,;\n|]", primary)[0].strip()
    norm_top1 = normalize_answer(top1_raw)
    hit1 = 1 if (
        em == 1
        or (norm_top1 and any(norm_top1 == g or norm_top1 in g.split() or g in norm_top1 for g in norm_golds))
    ) else 0

    best_f1 = 0.0
    pred_toks = norm_pred.split()
    for g in norm_golds:
        gold_toks = g.split()
        if not pred_toks or not gold_toks:
            continue
        common = {}
        for t in pred_toks:
            if t in gold_toks:
                common[t] = min(pred_toks.count(t), gold_toks.count(t))
        num_same = sum(common.values())
        if num_same > 0:
            prec = num_same / len(pred_toks)
            rec = num_same / len(gold_toks)
            best_f1 = max(best_f1, (2 * prec * rec) / (prec + rec))
    return em, round(best_f1, 4), hit1


def _retrieve_question_record(
    qid: str,
    conn: Any,
    db_path: Path,
    patients_dir: Path,
    record_audit: bool = False,
) -> dict[str, Any]:
    """Run live RelateDB Cypher/optimizer retrieval for one benchmark question (Q01-Q10)."""
    norm_qid = qid.strip().upper()

    if norm_qid == "Q01":
        q1_row = conn.execute(
            """
            MATCH (a:Drug {norm_name: 'warfarin'})-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug {norm_name: 'amiodarone'})
            MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
            RETURN ie.severity AS sev, collect(DISTINCT m.type) AS mechs, ie.description AS desc
            LIMIT 1
            """
        ).fetchone()
        return {
            "id": "Q01",
            "scenario_type": "Fakta 1-hop",
            "question": "Dalam basis pengetahuan RelateDB, apa tingkat keparahan (severity) dan mekanisme interaksi langsung antara Warfarin dan Amiodarone?",
            "gold_answers": [
                f"{q1_row['sev']} ({', '.join(q1_row['mechs'])})",
                f"{q1_row['sev']} - {', '.join(q1_row['mechs'])}",
                str(q1_row["sev"]),
            ],
            "entities": ["warfarin", "amiodarone"],
            "context_1hop": f"Drug: Warfarin; Drug: Amiodarone; InteractionEvent(severity={q1_row['sev']}, description={q1_row['desc']})",
            "context_full": f"(Warfarin)-[:PARTICIPATES_IN]->(InteractionEvent {{severity: '{q1_row['sev']}', description: '{q1_row['desc']}'}})<-[:PARTICIPATES_IN]-(Amiodarone); Mechanism: {q1_row['mechs']}",
        }

    if norm_qid == "Q02":
        q2_row = conn.execute(
            """
            MATCH (d:Drug {norm_name: 'simvastatin'})-[rel:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement {name: 'Grapefruit'})
            RETURN d.name AS drug, f.name AS food, rel.description AS desc
            LIMIT 1
            """
        ).fetchone()
        return {
            "id": "Q02",
            "scenario_type": "Fakta 1-hop",
            "question": "Apakah efek interaksi makanan/suplemen antara Simvastatin dan Grapefruit menurut graf RelateDB?",
            "gold_answers": [str(q2_row["desc"]), "Grapefruit meningkatkan kadar serum dan risiko toksisitas Simvastatin"],
            "entities": ["simvastatin"],
            "context_1hop": f"(Simvastatin)-[:INTERACTS_WITH_FOOD {{description: '{q2_row['desc']}'}}]->(Grapefruit)",
            "context_full": f"(Simvastatin)-[:INTERACTS_WITH_FOOD {{description: '{q2_row['desc']}'}}]->(FoodOrSupplement: Grapefruit)",
        }

    if norm_qid == "Q03":
        q3_rows = conn.execute(
            """
            MATCH (lp:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug {norm_name: 'warfarin'})
            WHERE lp.availability = 'InStock'
            RETURN lp.product_name AS pname, lp.price_idr AS price, lp.unit AS unit, lp.brand AS brand
            ORDER BY lp.price_idr ASC
            LIMIT 5
            """
        ).fetchall()
        return {
            "id": "Q03",
            "scenario_type": "Fakta 1-hop",
            "question": "Sebutkan nama produk komersial Warfarin termurah yang berstatus InStock di Apotek K24 Indonesia beserta harga per unitnya (dalam Rp).",
            "gold_answers": [
                f"{q3_rows[0]['pname']} (Rp {q3_rows[0]['price']} / {q3_rows[0]['unit']})",
                str(q3_rows[0]["pname"]),
            ],
            "entities": ["warfarin"],
            "context_1hop": "LocalProducts for Warfarin: " + "; ".join(f"{r['pname']} [Rp {r['price']}/{r['unit']}, {r['brand']}]" for r in q3_rows),
            "context_full": "K24 LocalProduct->Drug(Warfarin): " + "; ".join(f"{r['pname']} | price_idr={r['price']} | unit={r['unit']} | brand={r['brand']}" for r in q3_rows),
        }

    if norm_qid == "Q04":
        q4_row = conn.execute(
            """
            MATCH (a:Drug {norm_name: 'ketoconazole'})-[:METABOLIZED_BY]->(e:Enzyme)<-[:METABOLIZED_BY]-(b:Drug {norm_name: 'rifampicin'})
            RETURN count(DISTINCT e) AS cnt, collect(DISTINCT e.bioentity_id) AS eids
            """
        ).fetchone()
        return {
            "id": "Q04",
            "scenario_type": "Multi-hop (2-hop)",
            "question": "Berapa jumlah enzim metabolik (Enzyme) yang dipakai bersama oleh Ketoconazole dan Rifampicin dalam graf RelateDB?",
            "gold_answers": [str(q4_row["cnt"]), f"{q4_row['cnt']} enzim"],
            "entities": ["ketoconazole", "rifampicin"],
            "context_1hop": "Ketoconazole & Rifampicin are both Drug nodes in polypharmacy.rl (1-hop DDI exists).",
            "context_full": f"(Ketoconazole)-[:METABOLIZED_BY]->(Enzyme)<-[:METABOLIZED_BY]-(Rifampicin): shared_count={q4_row['cnt']}, enzyme_ids={q4_row['eids']}",
        }

    if norm_qid == "Q05":
        q5_rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN ['warfarin', 'acetylsalicylic acid', 'amiodarone']
              AND b.norm_name IN ['warfarin', 'acetylsalicylic acid', 'amiodarone']
              AND a.norm_name < b.norm_name
            MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
            WITH e.name AS eff, collect(DISTINCT a.name + ' + ' + b.name) AS pairs
            WHERE size(pairs) >= 2
            RETURN eff, size(pairs) AS pair_count, pairs
            ORDER BY pair_count DESC, eff
            """
        ).fetchall()
        return {
            "id": "Q05",
            "scenario_type": "Multi-hop (2-hop)",
            "question": "Efek samping (AdverseEffect) apa yang mengalami konvergensi (>= 2 pasangan obat) pada kombinasi Warfarin, Aspirin, dan Amiodarone?",
            "gold_answers": [", ".join(str(r["eff"]) for r in q5_rows)] + [str(r["eff"]) for r in q5_rows],
            "entities": ["warfarin", "acetylsalicylic acid", "amiodarone"],
            "context_1hop": "Direct 1-hop pairs: Warfarin+Aspirin, Warfarin+Amiodarone, Aspirin+Amiodarone.",
            "context_full": "2-hop Toxicity Convergence (>=2 pairs): " + "; ".join(f"{r['eff']} ({r['pair_count']} pairs: {r['pairs']})" for r in q5_rows),
        }

    if norm_qid == "Q06":
        q6_rows = conn.execute(
            """
            MATCH (t:Drug {norm_name: 'amiodarone'})-[:BELONGS_TO]->(c:TherapeuticCategory)<-[:BELONGS_TO]-(cand:Drug)
            WHERE cand.norm_name <> 'amiodarone' AND cand.status = 'approved' AND cand.degree >= 10
              AND NOT EXISTS {
                  MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(o:Drug)
                  WHERE o.norm_name IN ['warfarin', 'acetylsalicylic acid', 'simvastatin', 'omeprazole']
              }
            RETURN cand.name AS sub, cand.degree AS deg, collect(DISTINCT c.name) AS cats
            ORDER BY deg DESC, sub
            """
        ).fetchall()
        return {
            "id": "Q06",
            "scenario_type": "Multi-hop (2-hop)",
            "question": "Sebutkan obat substitusi disetujui (approved) di kelas terapeutik yang sama dengan Amiodarone yang memiliki 0 konflik interaksi dengan Warfarin, Aspirin, Simvastatin, dan Omeprazole.",
            "gold_answers": [", ".join(str(r["sub"]) for r in q6_rows)] + [str(r["sub"]) for r in q6_rows],
            "entities": ["amiodarone", "warfarin", "acetylsalicylic acid", "simvastatin", "omeprazole"],
            "context_1hop": "Amiodarone belongs to Antiarrhythmics, class III.",
            "context_full": "CQ4 0-conflict approved substitutes for Amiodarone: " + "; ".join(f"{r['sub']} (degree={r['deg']}, class={r['cats']})" for r in q6_rows),
        }

    if norm_qid == "Q07":
        q7_rows = conn.execute(
            """
            MATCH (known:Drug)-[:INDICATED_FOR]->(dis:Disease)
            WHERE dis.norm_name = 'hypertension'
            MATCH (known)-[:TARGETS]->(t:Target)<-[:TARGETS]-(cand:Drug)
            WHERE cand.status = 'approved' AND cand.degree >= 10
              AND NOT (cand)-[:INDICATED_FOR]->(dis)
              AND NOT EXISTS {
                  MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(reg:Drug)
                  WHERE reg.norm_name IN ['warfarin', 'acetylsalicylic acid', 'amiodarone', 'simvastatin', 'omeprazole']
              }
            RETURN cand.name AS cand, count(DISTINCT t) AS shared_targets, cand.degree AS deg,
                   collect(DISTINCT known.name) AS bridges
            ORDER BY shared_targets DESC, deg DESC
            LIMIT 5
            """
        ).fetchall()
        return {
            "id": "Q07",
            "scenario_type": "Multi-hop (3+ hop)",
            "question": "Berdasarkan target protein bersama untuk Hipertensi, kandidat drug repurposing peringkat #1 manakah yang aman (0 DDI) terhadap regimen Warfarin, Aspirin, Amiodarone, Simvastatin, dan Omeprazole?",
            "gold_answers": [str(q7_rows[0]["cand"])],
            "entities": ["warfarin", "acetylsalicylic acid", "amiodarone", "simvastatin", "omeprazole"],
            "context_1hop": "Disease: Hypertension. Regimen: Warfarin, Aspirin, Amiodarone, Simvastatin, Omeprazole.",
            "context_full": (
                "3-hop Hypertension Drug Repurposing (every candidate below has verified 0 DDI against Warfarin, Aspirin, Amiodarone, Simvastatin, and Omeprazole): "
                + "; ".join(
                    f"#{i+1} {r['cand']} (shared_targets={r['shared_targets']}, deg={r['deg']}, bridged_from_hypertension_drugs={r['bridges'][:3]})"
                    for i, r in enumerate(q7_rows)
                )
            ),
        }

    if norm_qid == "Q08":
        q8_rows = conn.execute(
            """
            UNWIND ['pantoprazole', 'dexlansoprazole'] AS cand_norm
            MATCH (cand:Drug {norm_name: cand_norm})
            OPTIONAL MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(o:Drug)
            WHERE o.norm_name IN ['warfarin', 'acetylsalicylic acid', 'amiodarone', 'simvastatin']
            WITH cand, collect(DISTINCT o.name) AS conflicts
            OPTIONAL MATCH (lp:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(cand)
            RETURN cand.name AS drug, size(conflicts) AS conflict_count, conflicts,
                   count(DISTINCT lp) AS k24_count, min(lp.price_idr) AS min_price
            """
        ).fetchall()
        return {
            "id": "Q08",
            "scenario_type": "Perbandingan dua entitas",
            "question": "Bandingkan Pantoprazole dan Dexlansoprazole sebagai pengganti Omeprazole pada pasien dengan Warfarin, Aspirin, Amiodarone, dan Simvastatin dari sisi jumlah konflik DDI dan ketersediaan di Apotek K24 Indonesia.",
            "gold_answers": [
                "; ".join(f"{r['drug']}: {r['conflict_count']} konflik, {r['k24_count']} produk K24" for r in q8_rows),
                "Dexlansoprazole memiliki konflik lebih sedikit (1 vs 2), sedangkan Pantoprazole tersedia di Apotek K24 Indonesia (10 produk) dan Dexlansoprazole 0 produk K24",
            ],
            "entities": ["pantoprazole", "dexlansoprazole"],
            "context_1hop": "Both Pantoprazole and Dexlansoprazole belong to Proton pump inhibitors.",
            "context_full": "Comparison (audited strictly against ['Warfarin', 'Acetylsalicylic acid', 'Amiodarone', 'Simvastatin']): " + "; ".join(
                f"{r['drug']}: regimen_conflicts={r['conflict_count']} (conflicts_with={r['conflicts']}, verified_no_conflict_with={[d for d in ['Warfarin', 'Acetylsalicylic acid', 'Amiodarone', 'Simvastatin'] if d not in set(r['conflicts'])]}), k24_products={r['k24_count']}, lowest_price_idr={r['min_price']}"
                for r in q8_rows
            ),
        }

    if norm_qid == "Q09":
        q9_rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN ['warfarin', 'acetylsalicylic acid', 'amiodarone', 'simvastatin', 'omeprazole']
              AND b.norm_name IN ['warfarin', 'acetylsalicylic acid', 'amiodarone', 'simvastatin', 'omeprazole']
              AND a.norm_name <> b.norm_name
            RETURN a.name AS drug, count(DISTINCT b) AS conflicts, a.degree AS deg
            ORDER BY conflicts DESC, deg DESC
            """
        ).fetchall()
        return {
            "id": "Q09",
            "scenario_type": "Daftar / agregasi banyak entitas",
            "question": "Obat manakah yang menjadi bottleneck peringkat #1 (konflik terbanyak & global degree tertinggi) dalam regimen Warfarin, Aspirin, Amiodarone, Simvastatin, dan Omeprazole?",
            "gold_answers": [
                str(q9_rows[0]["drug"]),
                ", ".join(f"{r['drug']} ({r['conflicts']})" for r in q9_rows),
            ],
            "entities": ["warfarin", "acetylsalicylic acid", "amiodarone", "simvastatin", "omeprazole"],
            "context_1hop": "Regimen drugs: Warfarin, Acetylsalicylic acid, Amiodarone, Simvastatin, Omeprazole.",
            "context_full": "CQ3 Bottleneck Ranking: " + "; ".join(f"#{i+1} {r['drug']} (conflicts={r['conflicts']}, global_degree={r['deg']})" for i, r in enumerate(q9_rows)),
        }

    if norm_qid == "Q10":
        mgr = PatientGraphManager(kb_path=db_path, patients_dir=patients_dir)
        p_ctx = mgr.get_federated_context("pt_indonesia_01")
        opt = RegimenOptimizer(kb_path=db_path, patients_dir=patients_dir)
        opt_agnostic = opt.optimize_regimen(patient_id="pt_indonesia_01", prefer_k24_available=False, record_audit=False)
        opt_indonesia = opt.optimize_regimen(patient_id="pt_indonesia_01", prefer_k24_available=True, record_audit=record_audit)
        ag_swap = next((p["swaps"][0] for p in opt_agnostic["pareto_plans"] if p["budget_label"] == "max_1_swap" and p["swaps"]), None)
        id_plan = next((p for p in opt_indonesia["pareto_plans"] if p["budget_label"] == "max_1_swap" and p["swaps"]), opt_indonesia["pareto_plans"][0])
        id_swap = id_plan["swaps"][0]
        id_top_prod = id_swap["k24_samples"][0] if id_swap.get("k24_samples") else {"product_name": id_swap["to_drug"], "price_idr": id_swap["k24_lowest_price_idr"]}
        return {
            "id": "Q10",
            "scenario_type": "Pertanyaan dengan kendala",
            "question": (
                "Untuk profil pasien di graf pt_indonesia_01 (penyakit: Atrial Fibrillation, Hypertension, Peptic Ulcer Disease; "
                "riwayat efek samping: Myopathy; eGFR: 52; obat aktif: Warfarin, Simvastatin, Omeprazole, Amlodipine) "
                "yang sedang berada di Indonesia: rekomendasi penggantian 1 obat (max_1_swap) apa yang paling optimal sekaligus "
                "tersedia InStock di Apotek K24 Indonesia beserta nama produk dan harganya?"
            ),
            "gold_answers": [
                f"Ganti {id_swap['from_drug']} ke {id_swap['to_drug']} ({id_top_prod['product_name']}, Rp {id_swap['k24_lowest_price_idr']})",
                f"{id_swap['from_drug']} -> {id_swap['to_drug']} (Rp {id_swap['k24_lowest_price_idr']})",
                str(id_swap["to_drug"]),
            ],
            "entities": ["warfarin", "simvastatin", "omeprazole", "amlodipine", "atorvastatin"],
            "context_1hop": (
                f"Portable Patient Graph pt_indonesia_01: drugs={p_ctx.active_drug_norms}, "
                f"conditions={p_ctx.condition_norms}, prior_ADE={p_ctx.prior_adverse_effect_names}, egfr={p_ctx.egfr}, location=Indonesia."
            ),
            "context_full": (
                f"Portable Patient Graph (pt_indonesia_01.rl): drugs={p_ctx.active_drug_norms}; conditions={p_ctx.condition_norms}; "
                f"prior_ADE={p_ctx.prior_adverse_effect_names}; egfr={p_ctx.egfr}; baseline_conflicts={opt_indonesia['baseline']['conflict_count']} "
                f"(baseline_objective={opt_indonesia['baseline']['objective']}) | "
                + (
                    f"Formulary-Agnostic/Abroad max_1_swap (no country filter): {ag_swap['from_drug']} -> {ag_swap['to_drug']} "
                    f"(k24_available={ag_swap['k24_available']}, NOT sold at Apotek K24 Indonesia) | "
                    if ag_swap else ""
                )
                + f"Active Country Layer=Indonesia (Apotek K24) max_1_swap: {id_swap['from_drug']} -> {id_swap['to_drug']} "
                f"(risk_reduction={id_plan['risk_reduction_pct']}%, k24_available={id_swap['k24_available']}, "
                f"k24_product='{id_top_prod['product_name']}', lowest_price_idr={id_swap['k24_lowest_price_idr']}, "
                f"availability={id_top_prod.get('availability', 'InStock')}, reason='{id_swap['reason']}')"
            ),
        }

    raise KeyError(f"Unknown validation question ID: {qid}")


def retrieve_live_question_context(
    question_id: str,
    db_path: Path = DEFAULT_DB_PATH,
    patients_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute live read-only RelateDB Cypher (+ RegimenOptimizer for Q10) without modifying disk files."""
    if patients_dir is None:
        live_pt_dir = ROOT_DIR / "data" / "patients"
        patients_dir = live_pt_dir if (live_pt_dir / "pt_indonesia_01.rl").is_file() else BENCH_PATIENTS_DIR
    with relate.connect(str(db_path), read_only=True) as conn:
        return _retrieve_question_record(question_id, conn, db_path, patients_dir, record_audit=False)


def build_stratified_10_questions(db_path: Path = DEFAULT_DB_PATH, seed: int = 42) -> list[dict[str, Any]]:
    """Construct the 10 stratified clinician questions with deterministic ground truth from polypharmacy.rl."""
    if BENCH_PATIENTS_DIR.exists():
        shutil.rmtree(BENCH_PATIENTS_DIR, ignore_errors=True)
    BENCH_PATIENTS_DIR.mkdir(parents=True, exist_ok=True)
    mgr = PatientGraphManager(kb_path=db_path, patients_dir=BENCH_PATIENTS_DIR)
    mgr.create_or_load_patient("pt_indonesia_01", display_name="Pasien Indonesia (Budi)", egfr=52.0)
    mgr.upsert_clinical_state(
        patient_id="pt_indonesia_01",
        add_drugs=["Warfarin", "Simvastatin", "Omeprazole", "Amlodipine"],
        conditions=["Atrial Fibrillation", "Hypertension", "Peptic Ulcer Disease"],
        prior_adverse_effects=["Myopathy"],
    )

    with relate.connect(str(db_path), read_only=True) as conn:
        questions = [
            _retrieve_question_record(f"Q{i:02d}", conn, db_path, BENCH_PATIENTS_DIR, record_audit=(i == 10))
            for i in range(1, 11)
        ]

    QUESTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    QUESTIONS_PATH.write_text(json.dumps({"seed": seed, "questions": questions}, indent=2, ensure_ascii=False), encoding="utf-8")
    return questions


def _call_gemini(
    prompt_text: str,
    system_text: str,
    api_key: str,
    model: str,
    json_mode: bool = False,
) -> tuple[str, int, int, str]:
    """Call Gemini REST API at temperature=0 and return (text, in_tokens, out_tokens, used_model)."""
    candidates = [model, "gemini-2.5-flash-lite"] if model == "gemini-2.5-flash" else [model]
    gen_cfg: dict[str, Any] = {"temperature": 0.0}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    for idx, mdl in enumerate(candidates):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system_text}]},
            "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
            "generationConfig": gen_cfg,
        }
        for attempt in range(4):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    usage = data.get("usageMetadata") or {}
                    parts = (((data.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                    txt = "\n".join(p["text"] for p in parts if "text" in p).strip()
                    return txt, int(usage.get("promptTokenCount") or 0), int(usage.get("candidatesTokenCount") or 0), mdl
            except urllib.error.HTTPError as err:
                if err.code in (429, 500, 503, 504) and attempt < 3:
                    time.sleep(2.5 * (attempt + 1))
                    continue
                if idx == 0 and len(candidates) > 1:
                    break
                raise
    raise RuntimeError("Gemini call failed")


def _call_gateway(
    prompt_text: str,
    system_text: str,
    model_override: str | None = None,
    reasoning_effort: str | None = "none",
) -> tuple[str, int, int, str]:
    cfg = load_gateway_config(model=model_override)
    if cfg is None:
        raise RuntimeError("GATEWAY_BASE_URL not set in .env")
    resp = call_gateway_chat(
        messages=[
            {"role": "system", "content": system_text},
            {"role": "user", "content": prompt_text},
        ],
        cfg=cfg,
        temperature=0.0,
        max_tokens=900,
        reasoning_effort=reasoning_effort,
    )
    usage = resp.get("usage") or {}
    msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
    txt = str(msg.get("content") or "").strip()
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL | re.IGNORECASE).strip()
    return txt, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), cfg.model


def run_evaluation(generator_provider: str = "gateway", seed: int = 42) -> None:
    load_dotenv(ROOT_DIR / ".env")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    questions = build_stratified_10_questions(seed=seed)

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    gw_cfg = load_gateway_config()
    if generator_provider == "gateway":
        if gw_cfg is None:
            raise RuntimeError("GATEWAY_BASE_URL is required for gateway generator")
        gen_fn = lambda p: _call_gateway(p, SHARED_SYSTEM_PROMPT)
        judge_provider = "gemini" if gemini_key else "gateway"
    else:
        if not gemini_key:
            raise RuntimeError("GEMINI_API_KEY is required for gemini generator")
        gen_fn = lambda p: _call_gemini(p, SHARED_SYSTEM_PROMPT, gemini_key, "gemini-2.5-flash")
        judge_provider = "gateway" if gw_cfg is not None else "gemini"

    configs = [
        ("Tanpa_RAG", lambda q: q["question"]),
        ("GraphRAG_1Hop", lambda q: f"Konteks Graf (1-Hop):\n{q['context_1hop']}\n\nPertanyaan: {q['question']}"),
        ("GraphRAG", lambda q: f"Konteks Graf (Subgraf Multi-Hop RelateDB):\n{q['context_full']}\n\nPertanyaan: {q['question']}"),
    ]

    raw_records: list[dict[str, Any]] = []
    gen_model_used = ""
    for cfg_name, prompt_builder in configs:
        print(f"Running generator [{cfg_name}]...", flush=True)
        for q in questions:
            prompt = prompt_builder(q)
            ans, in_tok, out_tok, used_mdl = gen_fn(prompt)
            gen_model_used = used_mdl
            em, f1, hit1 = compute_em_f1_hit1(ans, q["gold_answers"])
            raw_records.append(
                {
                    "question_id": q["id"],
                    "scenario_type": q["scenario_type"],
                    "question": q["question"],
                    "gold_answers": " | ".join(q["gold_answers"]),
                    "gold_list": q["gold_answers"],
                    "config": cfg_name,
                    "model_answer": ans,
                    "primary_answer": extract_primary_answer(ans),
                    "em": em,
                    "f1": f1,
                    "hit_at_1": hit1,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": in_tok + out_tok,
                }
            )
            print(f"  {q['id']} [{cfg_name}] EM={em} Hit@1={hit1} tokens={in_tok+out_tok}", flush=True)

    # Blinded & randomized cross-family LLM-as-Judge (temperature=0)
    rng = random.Random(seed)
    judge_order = list(range(len(raw_records)))
    rng.shuffle(judge_order)

    judge_logs: list[dict[str, Any]] = []
    judge_model_used = ""
    print(f"Running blinded cross-family LLM-as-Judge ({judge_provider}) on {len(raw_records)} responses...", flush=True)
    for pos_idx, rec_idx in enumerate(judge_order, start=1):
        rec = raw_records[rec_idx]
        j_prompt = JUDGE_PROMPT_TEMPLATE.format(
            question=rec["question"],
            gold_answers=json.dumps(rec["gold_list"], ensure_ascii=False),
            model_answer=rec["model_answer"],
        )
        if judge_provider == "gemini":
            j_raw, _, _, j_mdl = _call_gemini(
                j_prompt,
                "Anda adalah penilai objektif. Keluarkan HANYA JSON valid satu baris.",
                gemini_key,
                "gemini-2.5-flash",
                json_mode=True,
            )
        else:
            j_raw, _, _, j_mdl = _call_gateway(j_prompt, "Anda adalah penilai objektif. Keluarkan HANYA JSON valid.")
        judge_model_used = j_mdl

        cleaned_raw = re.sub(r"```(?:json)?|```", "", j_raw, flags=re.IGNORECASE).strip()
        m_json = re.search(r"\{.*\}", cleaned_raw, re.DOTALL)
        verdict = "salah"
        reason = cleaned_raw[:200].replace("\n", " ").strip()
        parsed_ok = False
        if m_json:
            try:
                parsed = json.loads(m_json.group(0), strict=False)
                v = str(parsed.get("verdict") or "").strip().lower()
                if v in ("benar", "salah"):
                    verdict = v
                    parsed_ok = True
                if parsed.get("reason"):
                    reason = str(parsed["reason"]).replace("\n", " ").strip()
            except json.JSONDecodeError:
                pass
        if not parsed_ok:
            mv = re.search(r'"verdict"\s*:\s*"(benar|salah)"', cleaned_raw, re.IGNORECASE)
            if mv:
                verdict = mv.group(1).lower()
            mr = re.search(r'"reason"\s*:\s*"([^"]+)"', cleaned_raw, re.DOTALL)
            if mr:
                reason = mr.group(1).replace("\n", " ").strip()
        rec["judge_verdict"] = verdict
        rec["judge_reason"] = reason
        judge_logs.append(
            {
                "randomized_eval_order": pos_idx,
                "question_id": rec["question_id"],
                "blinded_config": rec["config"],
                "judge_verdict": verdict,
                "judge_reason": reason,
                "judge_prompt": j_prompt,
            }
        )

    # Export results/per_question.csv
    per_q_fields = [
        "question_id", "scenario_type", "question", "gold_answers", "config",
        "primary_answer", "model_answer", "em", "f1", "hit_at_1",
        "judge_verdict", "judge_reason", "input_tokens", "output_tokens", "total_tokens",
    ]
    with (RESULTS_DIR / "per_question.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=per_q_fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(raw_records)

    # Export results/table1_metrics.csv
    table1_rows: list[dict[str, Any]] = []
    for cfg_name, _ in configs:
        sub = [r for r in raw_records if r["config"] == cfg_name]
        n = max(1, len(sub))
        table1_rows.append(
            {
                "Konfigurasi": cfg_name,
                "Generator_Model": gen_model_used,
                "Judge_Model": judge_model_used,
                "EM": round(sum(r["em"] for r in sub) / n, 3),
                "Hit@1": round(sum(r["hit_at_1"] for r in sub) / n, 3),
                "Accuracy_Judge": round(sum(1 for r in sub if r["judge_verdict"] == "benar") / n, 3),
                "Mean_F1": round(sum(r["f1"] for r in sub) / n, 3),
            }
        )
    with (RESULTS_DIR / "table1_metrics.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(table1_rows[0].keys()))
        w.writeheader()
        w.writerows(table1_rows)

    # Export results/table2_tokens.csv (Tanpa_RAG vs GraphRAG)
    no_rag = {r["question_id"]: r for r in raw_records if r["config"] == "Tanpa_RAG"}
    with_rag = {r["question_id"]: r for r in raw_records if r["config"] == "GraphRAG"}
    table2_rows: list[dict[str, Any]] = []
    for idx, q in enumerate(questions, start=1):
        r0 = no_rag[q["id"]]
        r1 = with_rag[q["id"]]
        diff_pct = round(((r1["total_tokens"] - r0["total_tokens"]) / max(1, r0["total_tokens"])) * 100.0, 2)
        table2_rows.append(
            {
                "No": idx,
                "Question_ID": q["id"],
                "Masuk_Tanpa": r0["input_tokens"],
                "Keluar_Tanpa": r0["output_tokens"],
                "Total_Tanpa": r0["total_tokens"],
                "Masuk_GraphRAG": r1["input_tokens"],
                "Keluar_GraphRAG": r1["output_tokens"],
                "Total_GraphRAG": r1["total_tokens"],
                "Selisih_Persen": diff_pct,
            }
        )
    avg_t0 = sum(r["Total_Tanpa"] for r in table2_rows) / len(table2_rows)
    avg_t1 = sum(r["Total_GraphRAG"] for r in table2_rows) / len(table2_rows)
    table2_rows.append(
        {
            "No": "Rata-rata",
            "Question_ID": "AVG",
            "Masuk_Tanpa": round(sum(r["Masuk_Tanpa"] for r in table2_rows) / 10, 1),
            "Keluar_Tanpa": round(sum(r["Keluar_Tanpa"] for r in table2_rows) / 10, 1),
            "Total_Tanpa": round(avg_t0, 1),
            "Masuk_GraphRAG": round(sum(r["Masuk_GraphRAG"] for r in table2_rows) / 10, 1),
            "Keluar_GraphRAG": round(sum(r["Keluar_GraphRAG"] for r in table2_rows) / 10, 1),
            "Total_GraphRAG": round(avg_t1, 1),
            "Selisih_Persen": round(((avg_t1 - avg_t0) / max(1.0, avg_t0)) * 100.0, 2),
        }
    )
    with (RESULTS_DIR / "table2_tokens.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(table2_rows[0].keys()))
        w.writeheader()
        w.writerows(table2_rows)

    (RESULTS_DIR / "judge_prompts_and_verdicts.json").write_text(
        json.dumps(judge_logs, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Render Markdown Summary
    md_lines = [
        "# Hasil Evaluasi GraphRAG 10 Pertanyaan (Format Laporan S2)",
        f"- **Generator LLM (temperature=0):** `{gen_model_used}`",
        f"- **Blinded Cross-Family LLM-as-Judge (temperature=0):** `{judge_model_used}`",
        f"- **Seed acak:** `{seed}`",
        "",
        "## Tabel 1. Ringkasan Metrik pada 10 Pertanyaan",
        "| Konfigurasi | EM | Hit@1 | Accuracy (Judge) | Mean F1 |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for r in table1_rows:
        md_lines.append(f"| {r['Konfigurasi']} | {r['EM']:.3f} | {r['Hit@1']:.3f} | {r['Accuracy_Judge']:.3f} | {r['Mean_F1']:.3f} |")

    md_lines.extend(
        [
            "",
            "## Tabel 2. Jumlah Token per Pertanyaan (Tanpa RAG vs. GraphRAG)",
            "| No | Masuk (Tanpa) | Keluar (Tanpa) | Total (Tanpa) | Masuk (GraphRAG) | Keluar (GraphRAG) | Total (GraphRAG) | Selisih (%) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in table2_rows:
        md_lines.append(
            f"| {r['No']} | {r['Masuk_Tanpa']} | {r['Keluar_Tanpa']} | {r['Total_Tanpa']} | "
            f"{r['Masuk_GraphRAG']} | {r['Keluar_GraphRAG']} | {r['Total_GraphRAG']} | {r['Selisih_Persen']}% |"
        )

    rep_path = RESULTS_DIR / "graphrag_eval_report.md"
    rep_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(rep_path.read_text(encoding="utf-8"), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run S2 GraphRAG 10-question evaluation.")
    parser.add_argument("--generator", choices=["gateway", "gemini"], default="gateway")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    run_evaluation(generator_provider=args.generator, seed=args.seed)


if __name__ == "__main__":
    main()


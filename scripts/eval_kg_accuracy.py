"""Offline Knowledge Graph Accuracy & Ranking Verification (Hidden-Answer Exams).

Evaluates three deterministic graph benchmarks on data/polypharmacy.rl:
  1. Held-Out DDI Edge Prediction (80/20 edge-masked split -> AUC-ROC, PR-AUC, P@K, Recall@K, Brier)
     + coverage check on data/benchmark/ddi_holdout.json
  2. Leave-One-Out Drug Repurposing Ranking (CQ7 guilt-by-target vs degree-only baseline ->
     Hit@1, Hit@3, Hit@5, Hit@10, MRR, MAP, AUC-ROC)
  3. Indonesian Apotek K24 Entity-Linking Audit Export (stratified 60 matched + 20 unmatched rows)

Outputs under results/:
  - results/kg_ddi_eval.csv
  - results/kg_repurposing_eval.csv
  - results/k24_linking_audit.csv
  - results/kg_accuracy_summary.md
"""

from __future__ import annotations

import csv
import itertools
import json
import random
import sys
from pathlib import Path
from typing import Any

import numpy as np
import relate
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedKFold

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from mechanistic_scorer import _load_drug_profiles, compute_pair_features  # noqa: E402

ROOT_DIR = _SCRIPTS_DIR.parent
DEFAULT_DB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_HOLDOUT_PATH = ROOT_DIR / "data" / "benchmark" / "ddi_holdout.json"
DEFAULT_K24_JSONL = ROOT_DIR / "Dataset" / "Raw" / "k24klik_products.jsonl"
RESULTS_DIR = ROOT_DIR / "results"


def eval_ddi_edge_prediction(
    db_path: Path = DEFAULT_DB_PATH,
    holdout_path: Path = DEFAULT_HOLDOUT_PATH,
    seed: int = 42,
) -> dict[str, Any]:
    """80/20 edge-masked DDI link prediction using purely non-DDI biological features."""
    with relate.connect(str(db_path), read_only=True) as conn:
        profiles = _load_drug_profiles(conn)
        pos_rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name < b.norm_name
            RETURN DISTINCT a.norm_name AS u, b.norm_name AS v
            """
        ).fetchall()

    pos_pairs = sorted({(str(r["u"]), str(r["v"])) for r in pos_rows})
    pos_set = set(pos_pairs)
    all_drugs = sorted(profiles.keys())
    neg_pairs = [(u, v) for u, v in itertools.combinations(all_drugs, 2) if (u, v) not in pos_set]

    rng = random.Random(seed)
    rng.shuffle(pos_pairs)
    rng.shuffle(neg_pairs)

    # 80/20 split on degree-balanced sample (12,000 pos + 12,000 neg train; 3,000 pos + 15,000 neg needle-in-haystack test)
    train_pos = pos_pairs[:12000]
    train_neg = neg_pairs[:12000]
    test_pos = pos_pairs[12000:15000]
    test_neg = neg_pairs[12000:27000]

    X_train = np.asarray([compute_pair_features(profiles[u], profiles[v])[0] for u, v in train_pos + train_neg], dtype=np.float64)
    y_train = np.asarray([1] * len(train_pos) + [0] * len(train_neg), dtype=np.int32)

    X_test = np.asarray([compute_pair_features(profiles[u], profiles[v])[0] for u, v in test_pos + test_neg], dtype=np.float64)
    y_test = np.asarray([1] * len(test_pos) + [0] * len(test_neg), dtype=np.int32)

    base_clf = HistGradientBoostingClassifier(
        max_depth=4,
        max_iter=150,
        learning_rate=0.08,
        min_samples_leaf=30,
        random_state=seed,
    )
    clf = CalibratedClassifierCV(
        estimator=base_clf,
        cv=StratifiedKFold(n_splits=3, shuffle=True, random_state=seed),
        method="sigmoid",
    )
    clf.fit(X_train, y_train)
    probs = clf.predict_proba(X_test)[:, 1]

    # Rank test pairs descending for P@K / Hits@K / Recall@K
    ranked_idx = np.argsort(-probs)
    ranked_y = y_test[ranked_idx]
    total_pos = int(y_test.sum())

    def _p_at_k(k: int) -> float:
        return round(float(ranked_y[:k].sum()) / k, 4)

    def _hits_at_k(k: int) -> int:
        return int(ranked_y[:k].sum())

    def _rec_at_k(k: int) -> float:
        return round(float(ranked_y[:k].sum()) / max(1, total_pos), 4)

    # Also evaluate non-DDI feature baseline (simple shared-entity count) for comparison
    raw_overlap = np.asarray([vec[0] + vec[3] + vec[6] + vec[11] for vec in X_test], dtype=np.float64)
    raw_idx = np.argsort(-raw_overlap)
    raw_y = y_test[raw_idx]

    holdout_checked = 0
    holdout_in_graph = 0
    if holdout_path.exists():
        h_rows = json.loads(holdout_path.read_text(encoding="utf-8"))
        for hr in h_rows:
            da, db = str(hr["drug_a"]).lower(), str(hr["drug_b"]).lower()
            if da in profiles and db in profiles:
                holdout_checked += 1
                u, v = sorted([da, db])
                if (u, v) in pos_set:
                    holdout_in_graph += 1

    rows = [
        {
            "method": "Calibrated_HGB_NonDDI",
            "test_pairs": len(y_test),
            "positives": total_pos,
            "base_rate": round(total_pos / len(y_test), 4),
            "auc_roc": round(float(roc_auc_score(y_test, probs)), 4),
            "pr_auc": round(float(average_precision_score(y_test, probs)), 4),
            "brier_score": round(float(brier_score_loss(y_test, probs)), 4),
            "p_at_10": _p_at_k(10),
            "p_at_50": _p_at_k(50),
            "p_at_100": _p_at_k(100),
            "hits_at_100": _hits_at_k(100),
            "recall_at_100": _rec_at_k(100),
        },
        {
            "method": "Raw_SharedCount_Baseline",
            "test_pairs": len(y_test),
            "positives": total_pos,
            "base_rate": round(total_pos / len(y_test), 4),
            "auc_roc": round(float(roc_auc_score(y_test, raw_overlap)), 4),
            "pr_auc": round(float(average_precision_score(y_test, raw_overlap)), 4),
            "brier_score": None,
            "p_at_10": round(float(raw_y[:10].sum()) / 10, 4),
            "p_at_50": round(float(raw_y[:50].sum()) / 50, 4),
            "p_at_100": round(float(raw_y[:100].sum()) / 100, 4),
            "hits_at_100": int(raw_y[:100].sum()),
            "recall_at_100": round(float(raw_y[:100].sum()) / max(1, total_pos), 4),
        },
    ]
    return {
        "rows": rows,
        "holdout_pairs_in_cohort": holdout_checked,
        "holdout_present_in_kb": holdout_in_graph,
    }


def eval_leave_one_out_repurposing(
    db_path: Path = DEFAULT_DB_PATH,
    max_evals: int = 120,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Leave-one-out INDICATED_FOR edge masking exam for CQ7 target-bridge ranking."""
    with relate.connect(str(db_path), read_only=True) as conn:
        drugs = conn.execute(
            """
            MATCH (d:Drug)
            WHERE d.status = 'approved'
            RETURN d.norm_name AS norm_name, d.degree AS degree
            """
        ).fetchall()
        drug_deg = {str(r["norm_name"]): int(r["degree"] or 0) for r in drugs}
        all_approved = sorted(drug_deg.keys())

        drug_targets: dict[str, set[str]] = {d: set() for d in all_approved}
        for r in conn.execute(
            "MATCH (d:Drug)-[:TARGETS]->(t:Target) RETURN d.norm_name AS dn, t.bioentity_id AS tid"
        ).fetchall():
            if str(r["dn"]) in drug_targets:
                drug_targets[str(r["dn"])].add(str(r["tid"]))

        dis_rows = conn.execute(
            """
            MATCH (d:Drug)-[:INDICATED_FOR]->(dis:Disease)
            WHERE d.status = 'approved'
            RETURN dis.norm_name AS disease, collect(DISTINCT d.norm_name) AS drugs
            """
        ).fetchall()

    # Build (disease, held_out_drug) leave-one-out exam items for diseases with >= 5 approved drugs
    cases: list[tuple[str, str, list[str]]] = []
    for r in dis_rows:
        dlist = sorted(str(x) for x in (r["drugs"] or []))
        if len(dlist) < 5:
            continue
        for held in dlist:
            # Require the held-out drug to have at least 1 Target so target-bridge signal exists
            if drug_targets.get(held):
                cases.append((str(r["disease"]), held, [x for x in dlist if x != held]))

    rng = random.Random(seed)
    rng.shuffle(cases)
    cases = cases[:max_evals]

    def _grade_method(method_name: str, score_fn) -> dict[str, Any]:
        hits = {1: 0, 3: 0, 5: 0, 10: 0}
        rr_sum = 0.0
        aucs: list[float] = []
        pr_aucs: list[float] = []

        for disease, held_out, remaining in cases:
            remaining_set = set(remaining)
            candidates = [d for d in all_approved if d not in remaining_set]
            scored = [(d, score_fn(d, remaining)) for d in candidates]
            scored.sort(key=lambda x: (-x[1], -drug_deg[x[0]], x[0]))

            rank = next((i + 1 for i, (d, _) in enumerate(scored) if d == held_out), len(scored))
            for k in hits:
                if rank <= k:
                    hits[k] += 1
            rr_sum += 1.0 / rank

            y_true = np.asarray([1 if d == held_out else 0 for d, _ in scored], dtype=np.int32)
            y_score = np.asarray([sc for _, sc in scored], dtype=np.float64)
            if y_true.sum() == 1 and len(np.unique(y_score)) > 1:
                aucs.append(float(roc_auc_score(y_true, y_score)))
                pr_aucs.append(float(average_precision_score(y_true, y_score)))

        n = max(1, len(cases))
        return {
            "method": method_name,
            "masked_cases": len(cases),
            "hit_at_1": round(hits[1] / n, 4),
            "hit_at_3": round(hits[3] / n, 4),
            "hit_at_5": round(hits[5] / n, 4),
            "hit_at_10": round(hits[10] / n, 4),
            "mrr": round(rr_sum / n, 4),
            "auc_roc": round(sum(aucs) / max(1, len(aucs)), 4),
            "pr_auc": round(sum(pr_aucs) / max(1, len(pr_aucs)), 4),
        }

    def _cq7_shared_target_score(cand: str, remaining: list[str]) -> float:
        ct = drug_targets.get(cand, set())
        if not ct:
            return 0.0
        # Count distinct shared targets bridged across known disease drugs (exact CQ7 logic)
        bridge_targets: set[str] = set()
        for kd in remaining:
            bridge_targets |= (ct & drug_targets.get(kd, set()))
        return float(len(bridge_targets)) + 1e-4 * drug_deg.get(cand, 0)

    def _jaccard_target_score(cand: str, remaining: list[str]) -> float:
        ct = drug_targets.get(cand, set())
        if not ct:
            return 0.0
        best_j = 0.0
        for kd in remaining:
            kt = drug_targets.get(kd, set())
            if kt:
                j = len(ct & kt) / len(ct | kt)
                if j > best_j:
                    best_j = j
        return best_j + 1e-5 * drug_deg.get(cand, 0)

    def _degree_only_score(cand: str, _remaining: list[str]) -> float:
        return float(drug_deg.get(cand, 0))

    return [
        _grade_method("CQ7_SharedTarget_Bridge", _cq7_shared_target_score),
        _grade_method("Target_MaxJaccard", _jaccard_target_score),
        _grade_method("Degree_Only_Baseline", _degree_only_score),
    ]


def export_k24_linking_audit(
    db_path: Path = DEFAULT_DB_PATH,
    jsonl_path: Path = DEFAULT_K24_JSONL,
    out_csv: Path = RESULTS_DIR / "k24_linking_audit.csv",
    seed: int = 42,
) -> dict[str, Any]:
    """Export deterministic 60 matched + 20 unmatched K24 rows for linking audit."""
    if not jsonl_path.exists():
        return {"exported": 0, "note": "k24klik_products.jsonl not found"}

    raw_by_sku: dict[str, dict[str, Any]] = {}
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rec = json.loads(line)
                raw_by_sku[str(rec.get("sku") or "")] = rec

    with relate.connect(str(db_path), read_only=True) as conn:
        lp_rows = conn.execute(
            """
            MATCH (lp:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug)
            RETURN lp.sku AS sku, lp.product_name AS product_name,
                   lp.composition AS composition, lp.brand AS brand,
                   lp.price_idr AS price_idr, lp.unit AS unit,
                   collect(DISTINCT d.name) AS linked_drugs
            """
        ).fetchall()

    matched_skus = {str(r["sku"]) for r in lp_rows}
    unmatched_raw = [rec for sku, rec in raw_by_sku.items() if sku not in matched_skus]

    rng = random.Random(seed)
    matched_sample = rng.sample([dict(r) for r in lp_rows], min(60, len(lp_rows)))
    unmatched_sample = rng.sample(unmatched_raw, min(20, len(unmatched_raw)))

    audit_rows: list[dict[str, Any]] = []
    for r in matched_sample:
        audit_rows.append(
            {
                "sample_type": "matched",
                "sku": r["sku"],
                "product_name": r["product_name"],
                "composition": r["composition"],
                "linked_drugs": "; ".join(r["linked_drugs"]),
                "brand": r["brand"],
                "price_idr": r["price_idr"],
                "unit": r["unit"],
                "manual_verdict": "",
            }
        )
    for r in unmatched_sample:
        audit_rows.append(
            {
                "sample_type": "unmatched",
                "sku": r.get("sku", ""),
                "product_name": r.get("product_name", ""),
                "composition": r.get("composition", ""),
                "linked_drugs": "",
                "brand": r.get("brand", ""),
                "price_idr": r.get("price_idr", ""),
                "unit": r.get("unit", ""),
                "manual_verdict": "",
            }
        )

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["sample_type", "sku", "product_name", "composition", "linked_drugs", "brand", "price_idr", "unit", "manual_verdict"],
        )
        writer.writeheader()
        writer.writerows(audit_rows)

    return {
        "total_k24_raw": len(raw_by_sku),
        "total_k24_linked": len(lp_rows),
        "audit_exported": len(audit_rows),
        "audit_csv": str(out_csv),
    }


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    ddi_res = eval_ddi_edge_prediction()
    rep_rows = eval_leave_one_out_repurposing()
    k24_res = export_k24_linking_audit()

    _write_csv(RESULTS_DIR / "kg_ddi_eval.csv", ddi_res["rows"])
    _write_csv(RESULTS_DIR / "kg_repurposing_eval.csv", rep_rows)

    lines = [
        "# Knowledge Graph Accuracy & Ranking Verification",
        "",
        "## 1. Held-Out DDI Edge Prediction (80/20 Edge-Masked Split, Non-DDI Features Only)",
        f"- `ddi_holdout.json` cohort coverage: **{ddi_res['holdout_present_in_kb']}/{ddi_res['holdout_pairs_in_cohort']}** pairs present in `polypharmacy.rl`",
        "",
        "| Method | Test Pairs | Positives | AUC-ROC | PR-AUC | Brier | P@10 | P@100 | Recall@100 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in ddi_res["rows"]:
        brier = r["brier_score"] if r["brier_score"] is not None else "-"
        lines.append(
            f"| {r['method']} | {r['test_pairs']} | {r['positives']} | {r['auc_roc']:.4f} | "
            f"{r['pr_auc']:.4f} | {brier} | {r['p_at_10']:.4f} | {r['p_at_100']:.4f} | {r['recall_at_100']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## 2. Leave-One-Out Drug Repurposing Ranking (CQ7)",
            "",
            "| Method | Masked Cases | Hit@1 | Hit@3 | Hit@5 | Hit@10 | MRR | AUC-ROC | PR-AUC |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in rep_rows:
        lines.append(
            f"| {r['method']} | {r['masked_cases']} | {r['hit_at_1']:.4f} | {r['hit_at_3']:.4f} | "
            f"{r['hit_at_5']:.4f} | {r['hit_at_10']:.4f} | {r['mrr']:.4f} | {r['auc_roc']:.4f} | {r['pr_auc']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## 3. Indonesian Apotek K24 Entity-Linking Audit Export",
            f"- Total scraped: **{k24_res.get('total_k24_raw', 0)}** | Linked to DrugBank nodes: **{k24_res.get('total_k24_linked', 0)}**",
            f"- Stratified sample exported for manual audit: `{k24_res.get('audit_csv', '')}` ({k24_res.get('audit_exported', 0)} rows)",
        ]
    )

    md_path = RESULTS_DIR / "kg_accuracy_summary.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(md_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()


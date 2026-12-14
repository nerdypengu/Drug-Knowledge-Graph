"""Phase 2B: Interpretable Open-World Mechanistic Risk Scorer.

Eliminates the false-safety assumption on drug pairs lacking an InteractionEvent
edge in data/polypharmacy.rl by extracting purely non-DDI biological features
(shared METABOLIZED_BY enzymes, TARGETS targets, TherapeuticCategory classes,
INDICATED_FOR diseases, and INTERACTS_WITH_FOOD profiles) and training a
calibrated classifier.
"""

from __future__ import annotations

import itertools
import random
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import relate
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict

from patient_graph_manager import DEFAULT_KB_PATH, PatientGraphManager, ROOT_DIR

DEFAULT_MODEL_PATH = ROOT_DIR / "data" / "models" / "mechanistic_risk.joblib"

FEATURE_NAMES: list[str] = [
    "shared_enzyme_count",
    "enzyme_jaccard",
    "enzyme_union_load",
    "shared_target_count",
    "target_jaccard",
    "target_union_load",
    "shared_category_count",
    "shared_category_flag",
    "shared_food_count",
    "food_jaccard",
    "food_union_load",
    "shared_disease_count",
    "disease_jaccard",
    "disease_union_load",
]


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _load_drug_profiles(conn: relate.Connection) -> dict[str, dict[str, Any]]:
    """Load non-DDI biological profiles for every Drug node in polypharmacy.rl."""
    drugs = conn.execute(
        """
        MATCH (d:Drug)
        RETURN d.norm_name AS norm_name, d.name AS name, d.drugbank_id AS drugbank_id,
               d.status AS status, d.degree AS degree
        """
    ).fetchall()
    profiles: dict[str, dict[str, Any]] = {
        str(r["norm_name"]): {
            "norm_name": str(r["norm_name"]),
            "name": str(r["name"]),
            "drugbank_id": str(r["drugbank_id"]),
            "status": str(r["status"]),
            "degree": int(r["degree"] or 0),
            "enzymes": set(),
            "targets": set(),
            "categories": set(),
            "foods": set(),
            "diseases": set(),
        }
        for r in drugs
    }

    for r in conn.execute(
        "MATCH (d:Drug)-[:METABOLIZED_BY]->(e:Enzyme) RETURN d.norm_name AS dn, e.bioentity_id AS eid"
    ).fetchall():
        p = profiles.get(str(r["dn"]))
        if p is not None:
            p["enzymes"].add(str(r["eid"]))

    for r in conn.execute(
        "MATCH (d:Drug)-[:TARGETS]->(t:Target) RETURN d.norm_name AS dn, t.bioentity_id AS tid"
    ).fetchall():
        p = profiles.get(str(r["dn"]))
        if p is not None:
            p["targets"].add(str(r["tid"]))

    for r in conn.execute(
        "MATCH (d:Drug)-[:BELONGS_TO]->(c:TherapeuticCategory) RETURN d.norm_name AS dn, c.name AS cname"
    ).fetchall():
        p = profiles.get(str(r["dn"]))
        if p is not None:
            p["categories"].add(str(r["cname"]))

    for r in conn.execute(
        "MATCH (d:Drug)-[:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement) RETURN d.norm_name AS dn, f.name AS fname"
    ).fetchall():
        p = profiles.get(str(r["dn"]))
        if p is not None:
            p["foods"].add(str(r["fname"]))

    for r in conn.execute(
        "MATCH (d:Drug)-[:INDICATED_FOR]->(dis:Disease) RETURN d.norm_name AS dn, dis.name AS dname"
    ).fetchall():
        p = profiles.get(str(r["dn"]))
        if p is not None:
            p["diseases"].add(str(r["dname"]))

    return profiles


def compute_pair_features(
    prof_a: dict[str, Any], prof_b: dict[str, Any]
) -> tuple[list[float], dict[str, Any]]:
    """Compute non-DDI topological features and exact shared biological paths."""
    shared_enz = sorted(prof_a["enzymes"] & prof_b["enzymes"])
    shared_tgt = sorted(prof_a["targets"] & prof_b["targets"])
    shared_cat = sorted(prof_a["categories"] & prof_b["categories"])
    shared_food = sorted(prof_a["foods"] & prof_b["foods"])
    shared_dis = sorted(prof_a["diseases"] & prof_b["diseases"])

    vec = [
        float(len(shared_enz)),
        _jaccard(prof_a["enzymes"], prof_b["enzymes"]),
        float(len(prof_a["enzymes"]) + len(prof_b["enzymes"])),
        float(len(shared_tgt)),
        _jaccard(prof_a["targets"], prof_b["targets"]),
        float(len(prof_a["targets"]) + len(prof_b["targets"])),
        float(len(shared_cat)),
        1.0 if shared_cat else 0.0,
        float(len(shared_food)),
        _jaccard(prof_a["foods"], prof_b["foods"]),
        float(len(prof_a["foods"]) + len(prof_b["foods"])),
        float(len(shared_dis)),
        _jaccard(prof_a["diseases"], prof_b["diseases"]),
        float(len(prof_a["diseases"]) + len(prof_b["diseases"])),
    ]
    details = {
        "shared_enzymes": shared_enz,
        "shared_targets": shared_tgt,
        "shared_categories": shared_cat,
        "shared_foods": shared_food,
        "shared_diseases": shared_dis,
    }
    return vec, details


def train_mechanistic_scorer(
    kb_path: Path | str = DEFAULT_KB_PATH,
    model_path: Path | str = DEFAULT_MODEL_PATH,
    max_pairs_per_class: int = 20000,
    random_seed: int = 42,
) -> dict[str, Any]:
    """Train and 5-fold cross-validate the calibrated non-DDI mechanistic risk scorer."""
    kb = Path(kb_path)
    out_path = Path(model_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with relate.connect(str(kb), read_only=True) as conn:
        profiles = _load_drug_profiles(conn)
        pos_rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name < b.norm_name
            RETURN DISTINCT a.norm_name AS u, b.norm_name AS v
            """
        ).fetchall()

    pos_pairs = {(str(r["u"]), str(r["v"])) for r in pos_rows}
    all_drugs = sorted(profiles.keys())
    neg_pairs = [
        (u, v) for u, v in itertools.combinations(all_drugs, 2) if (u, v) not in pos_pairs
    ]

    # Degree-stratified negative sampling so the classifier learns biological mechanisms, not raw DDI degree
    rng = random.Random(random_seed)
    pos_list = sorted(pos_pairs)
    rng.shuffle(pos_list)
    rng.shuffle(neg_pairs)

    def _deg_bucket(u: str, v: str) -> int:
        avg_d = 0.5 * (profiles[u]["degree"] + profiles[v]["degree"])
        return min(9, int(avg_d // 80))

    neg_by_bucket: dict[int, list[tuple[str, str]]] = {}
    for pair in neg_pairs:
        neg_by_bucket.setdefault(_deg_bucket(*pair), []).append(pair)

    sampled_pos: list[tuple[str, str]] = []
    sampled_neg: list[tuple[str, str]] = []
    for pair in pos_list:
        b = _deg_bucket(*pair)
        bucket_negs = neg_by_bucket.get(b)
        if bucket_negs:
            sampled_pos.append(pair)
            sampled_neg.append(bucket_negs.pop())
        if len(sampled_pos) >= max_pairs_per_class:
            break

    if len(sampled_pos) < min(max_pairs_per_class, len(pos_list), len(neg_pairs)):
        remaining_negs = [p for lst in neg_by_bucket.values() for p in lst]
        used_pos = set(sampled_pos)
        for pair in pos_list:
            if pair in used_pos or not remaining_negs:
                continue
            sampled_pos.append(pair)
            sampled_neg.append(remaining_negs.pop())
            if len(sampled_pos) >= max_pairs_per_class:
                break

    X_rows: list[list[float]] = []
    y_rows: list[int] = []
    for u, v in sampled_pos:
        vec, _ = compute_pair_features(profiles[u], profiles[v])
        X_rows.append(vec)
        y_rows.append(1)
    for u, v in sampled_neg:
        vec, _ = compute_pair_features(profiles[u], profiles[v])
        X_rows.append(vec)
        y_rows.append(0)

    X = np.asarray(X_rows, dtype=np.float64)
    y = np.asarray(y_rows, dtype=np.int32)

    base_clf = HistGradientBoostingClassifier(
        max_depth=4,
        max_iter=150,
        learning_rate=0.08,
        min_samples_leaf=30,
        random_state=random_seed,
    )
    inner_cv = StratifiedKFold(n_splits=3, shuffle=True, random_state=random_seed)
    calibrated = CalibratedClassifierCV(estimator=base_clf, cv=inner_cv, method="sigmoid")

    outer_cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=random_seed)
    oof_probs = cross_val_predict(calibrated, X, y, cv=outer_cv, method="predict_proba")[:, 1]
    auroc = float(roc_auc_score(y, oof_probs))
    auprc = float(average_precision_score(y, oof_probs))
    brier = float(brier_score_loss(y, oof_probs))

    calibrated.fit(X, y)

    metrics = {
        "n_positive": int(len(sampled_pos)),
        "n_negative": int(len(sampled_neg)),
        "cv_folds": 5,
        "auroc": round(auroc, 4),
        "auprc": round(auprc, 4),
        "brier_score": round(brier, 4),
        "model_family": "CalibratedClassifierCV(HistGradientBoostingClassifier)",
    }

    artifact = {
        "model": calibrated,
        "feature_names": FEATURE_NAMES,
        "metrics": metrics,
        "default_threshold": 0.50,
    }
    joblib.dump(artifact, out_path)
    return {"model_path": str(out_path), "metrics": metrics}


class OpenWorldMechanisticScorer:
    """Evaluates unrecorded drug pairs using calibrated biological topology features."""

    def __init__(
        self,
        kb_path: Path | str = DEFAULT_KB_PATH,
        model_path: Path | str = DEFAULT_MODEL_PATH,
    ) -> None:
        self.kb_path = Path(kb_path)
        self.model_path = Path(model_path)
        self._artifact: dict[str, Any] | None = None
        self._profiles: dict[str, dict[str, Any]] | None = None

    def _ensure_loaded(self) -> None:
        if self._artifact is None:
            if not self.model_path.exists():
                train_mechanistic_scorer(kb_path=self.kb_path, model_path=self.model_path)
            self._artifact = joblib.load(self.model_path)
        if self._profiles is None:
            with relate.connect(str(self.kb_path), read_only=True) as conn:
                self._profiles = _load_drug_profiles(conn)

    @property
    def metrics(self) -> dict[str, Any]:
        self._ensure_loaded()
        assert self._artifact is not None
        return dict(self._artifact["metrics"])

    def score_pair(
        self,
        drug_a: str,
        drug_b: str,
        threshold: float = 0.50,
    ) -> dict[str, Any]:
        """Return 3-state epistemic verdict for a pair (drug_a, drug_b)."""
        self._ensure_loaded()
        assert self._artifact is not None and self._profiles is not None

        mgr = PatientGraphManager(kb_path=self.kb_path)
        grounded = mgr.ground_clinical_entities(drugs=[drug_a, drug_b])
        g_drugs = grounded["grounded"]["drugs"]
        if len(g_drugs) < 2:
            return {
                "error": "Could not resolve both drugs against polypharmacy.rl.",
                "resolved": g_drugs,
                "unresolved": grounded["unresolved"]["drugs"],
            }

        da = g_drugs[0]
        db = g_drugs[1]
        norm_u, norm_v = sorted([str(da["norm_name"]), str(db["norm_name"])])

        with relate.connect(str(self.kb_path), read_only=True) as conn:
            ddi_rows = conn.execute(
                """
                MATCH (a:Drug {norm_name: $u})-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug {norm_name: $v})
                MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
                OPTIONAL MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
                RETURN ie.severity AS severity,
                       ie.description AS description,
                       collect(DISTINCT m.type) AS mechanisms,
                       collect(DISTINCT e.name) AS adverse_effects
                LIMIT 1
                """,
                {"u": norm_u, "v": norm_v},
            ).fetchall()

        prof_a = self._profiles[str(da["norm_name"])]
        prof_b = self._profiles[str(db["norm_name"])]
        vec, details = compute_pair_features(prof_a, prof_b)
        prob = float(self._artifact["model"].predict_proba(np.asarray([vec], dtype=np.float64))[0, 1])
        prob_rounded = round(prob, 4)

        if ddi_rows:
            r = dict(ddi_rows[0])
            return {
                "drug_a": da["name"],
                "drug_b": db["name"],
                "verdict": "CONFIRMED_DDI",
                "mechanistic_risk_probability": prob_rounded,
                "threshold": threshold,
                "confirmed_ddi": r,
                "biological_overlap": details,
                "explanation": (
                    f"Confirmed {r['severity']} InteractionEvent in polypharmacy.rl "
                    f"({', '.join(r['mechanisms'])})."
                ),
            }

        reasons: list[str] = []
        if details["shared_enzymes"]:
            reasons.append(f"{len(details['shared_enzymes'])} shared enzyme(s) ({', '.join(details['shared_enzymes'][:4])})")
        if details["shared_targets"]:
            reasons.append(f"{len(details['shared_targets'])} overlapping target(s) ({', '.join(details['shared_targets'][:4])})")
        if details["shared_categories"]:
            reasons.append(f"shared therapeutic class ({', '.join(details['shared_categories'][:2])})")
        if details["shared_diseases"]:
            reasons.append(f"{len(details['shared_diseases'])} shared indication(s) ({', '.join(details['shared_diseases'][:2])})")
        if details["shared_foods"]:
            reasons.append(f"{len(details['shared_foods'])} shared food interaction(s)")

        if prob >= threshold:
            verdict = "UNRECORDED_HIGH_MECHANISTIC_RISK"
            path_desc = "; ".join(reasons) if reasons else "non-DDI biological profile similarity"
            explanation = (
                f"No DDI edge in subgraph, but {prob_rounded:.2f} calibrated mechanistic collision risk "
                f"via {path_desc}."
            )
        else:
            verdict = "UNRECORDED_MECHANISTICALLY_DISTINCT"
            path_desc = "; ".join(reasons) if reasons else "no shared enzymes, targets, or ATC classes"
            explanation = (
                f"No DDI edge in subgraph and low calibrated risk ({prob_rounded:.2f} < {threshold:.2f}; {path_desc})."
            )

        return {
            "drug_a": da["name"],
            "drug_b": db["name"],
            "verdict": verdict,
            "mechanistic_risk_probability": prob_rounded,
            "threshold": threshold,
            "biological_overlap": details,
            "features": {name: round(val, 4) for name, val in zip(FEATURE_NAMES, vec)},
            "explanation": explanation,
        }


if __name__ == "__main__":
    res = train_mechanistic_scorer()
    print(f"Trained mechanistic scorer -> {res['model_path']}")
    print("5-fold CV metrics:", res["metrics"])
    scorer = OpenWorldMechanisticScorer()
    print("Sample pair (Ketoconazole, Simvastatin):", scorer.score_pair("Ketoconazole", "Simvastatin"))
    print("Sample pair (Metformin, Lisinopril):", scorer.score_pair("Metformin", "Lisinopril"))
    print("Sample unrecorded overlap check (Fluoxetine, Tramadol):", scorer.score_pair("Fluoxetine", "Tramadol"))

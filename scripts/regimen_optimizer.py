"""Phase 2A: Exact Multi-Objective Regimen Optimizer (Pure-Python Branch-and-Bound).

Replaces greedy single-drug substitution with simultaneous multi-slot Pareto
optimization across a patient's active regimen:
  1. Fetches candidate same-TherapeuticCategory peers (status='approved', degree>=10),
     excluding patient allergies and suspected prior-ADE culprit drugs.
  2. Fetches all pairwise InteractionEvent severities, AdverseEffect convergences,
     and shared METABOLIZED_BY Enzyme collisions in batched Cypher queries.
  3. Applies PatientGraphManager dynamic escalation rules (PriorADE / Condition / eGFR).
  4. Solves exact bounded branch-and-bound across swap budgets (1, 2, unconstrained)
     to return a Pareto frontier of auditable remediation plans.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import relate

from formulary_manager import (
    COUNTRY_META,
    DEFAULT_US_FDA_PATH,
    normalize_country,
    get_country_availability,
)
from patient_graph_manager import (
    CONDITION_RISK_EFFECTS,
    DEFAULT_KB_PATH,
    DEFAULT_PATIENTS_DIR,
    RENAL_IMPAIRMENT_EFFECTS,
    FederatedPatientContext,
    PatientGraphManager,
)

SEVERITY_WEIGHTS: dict[str, float] = {
    "Major": 10.0,
    "Moderate": 3.0,
    "Unspecified": 2.0,
    "Minor": 1.0,
}

ESCALATION_PENALTY = 12.0
CONVERGENCE_PENALTY = 1.5
ENZYME_WEIGHT = 0.25
SWAP_TIEBREAKER = 0.1
PATIENT_CONTRAINDICATED_SLOT_PENALTY = 50.0
LOCAL_UNAVAILABLE_ORIGINAL_PENALTY = 15.0
LOCAL_UNAVAILABLE_CAND_PENALTY = 5.0


@dataclass
class CandidateOption:
    norm_name: str
    name: str
    drugbank_id: str
    degree: int
    shared_categories: list[str]
    is_original: bool
    slot_penalty: float = 0.0
    disease_aligned: bool = False
    locally_unavailable: bool = False


class RegimenOptimizer:
    """Simultaneous multi-slot regimen optimizer over RelateDB + PatientGraphManager."""

    def __init__(
        self,
        kb_path: Path | str | None = None,
        patients_dir: Path | str | None = None,
        us_db_path: Path | str | None = None,
    ) -> None:
        self.mgr = PatientGraphManager(kb_path=kb_path, patients_dir=patients_dir)
        self.kb_path = self.mgr.kb_path
        self.patients_dir = self.mgr.patients_dir
        self.us_db_path = Path(us_db_path) if us_db_path else DEFAULT_US_FDA_PATH

    def optimize_regimen(
        self,
        drugs: list[str] | None = None,
        patient_id: str | None = None,
        min_global_degree: int = 10,
        max_candidates_per_slot: int = 10,
        record_audit: bool = True,
        prefer_k24_available: bool = False,
        country: str | None = None,
    ) -> dict[str, Any]:
        """Compute Pareto-optimal 1-swap, 2-swap, and unconstrained plans under a pluggable country formulary."""
        ctx: FederatedPatientContext | None = None
        if patient_id:
            ctx = self.mgr.get_federated_context(patient_id)
            if not drugs:
                drugs = list(ctx.active_drug_norms)

        raw_drugs = [str(d).strip() for d in (drugs or []) if str(d).strip()]
        grounded = self.mgr.ground_clinical_entities(drugs=raw_drugs)
        resolved = grounded["grounded"]["drugs"]
        unresolved = grounded["unresolved"]["drugs"]

        if len(resolved) < 2:
            return {
                "patient_id": patient_id,
                "resolved": resolved,
                "unresolved": unresolved,
                "baseline": None,
                "pareto_plans": [],
                "note": "At least 2 resolved drugs are required for multi-slot regimen optimization.",
            }

        allergy_set = set(ctx.allergy_drug_norms) if ctx else set()
        suspected_ade_set = set(ctx.suspected_ade_drug_norms) if ctx else set()
        prior_ade_set = set(ctx.prior_adverse_effect_names) if ctx else set()
        cond_norms = set(ctx.condition_norms) if ctx else set()

        # Build condition/renal risk effect lookup for dynamic escalation
        cond_risk_effects: set[str] = set()
        for cn in cond_norms:
            cond_risk_effects |= CONDITION_RISK_EFFECTS.get(cn, set())
        if ctx and ctx.egfr is not None and float(ctx.egfr) < 60.0:
            cond_risk_effects |= RENAL_IMPAIRMENT_EFFECTS
        patient_risk_effects = prior_ade_set | cond_risk_effects

        slots: list[list[CandidateOption]] = []
        orig_norms = [str(d["norm_name"]) for d in resolved]
        orig_set = set(orig_norms)

        washout_entries = [
            w for w in (ctx.washout_drugs if ctx else []) if str(w["norm_name"]) not in orig_set
        ]
        washout_norms = [str(w["norm_name"]) for w in washout_entries]
        washout_name_by_norm = {str(w["norm_name"]): str(w["name"]) for w in washout_entries}

        with relate.connect(str(self.kb_path), read_only=True) as conn:
            # 1. Fetch same-category approved candidates for each slot
            for d in resolved:
                orig_norm = str(d["norm_name"])
                slot_pen = (
                    PATIENT_CONTRAINDICATED_SLOT_PENALTY
                    if (orig_norm in allergy_set or orig_norm in suspected_ade_set)
                    else 0.0
                )
                orig_opt = CandidateOption(
                    norm_name=orig_norm,
                    name=str(d["name"]),
                    drugbank_id=str(d["drugbank_id"]),
                    degree=int(d.get("degree") or 0),
                    shared_categories=list(d.get("categories") or []),
                    is_original=True,
                    slot_penalty=slot_pen,
                )

                target_dis_rows = conn.execute(
                    """
                    MATCH (target:Drug {norm_name: $target})-[:INDICATED_FOR]->(dis:Disease)
                    RETURN collect(DISTINCT dis.norm_name) AS dis_norms
                    """,
                    {"target": orig_norm},
                ).fetchall()
                target_diseases = set(target_dis_rows[0]["dis_norms"] or []) if target_dis_rows else set()

                peer_rows = conn.execute(
                    """
                    MATCH (target:Drug {norm_name: $target})-[:BELONGS_TO]->(cat:TherapeuticCategory)<-[:BELONGS_TO]-(cand:Drug)
                    WHERE cand.norm_name <> $target
                      AND cand.status = 'approved'
                      AND cand.degree >= $min_deg
                    OPTIONAL MATCH (cand)-[:INDICATED_FOR]->(dis:Disease)
                    WITH cand, collect(DISTINCT cat.name) AS shared_cats,
                         collect(DISTINCT dis.norm_name) AS dis_norms
                    RETURN cand.norm_name AS norm_name, cand.name AS name,
                           cand.drugbank_id AS drugbank_id, cand.degree AS degree,
                           shared_cats, dis_norms
                    ORDER BY size(shared_cats) DESC, cand.degree DESC
                    LIMIT $lim
                    """,
                    {
                        "target": orig_norm,
                        "min_deg": max(1, min_global_degree),
                        "lim": max_candidates_per_slot * 4,
                    },
                ).fetchall()

                # Guard against multi-class combination ATC artifacts (e.g. Simvastatin -> Linagliptin):
                # when target has recorded INDICATED_FOR diseases, require >= 50% disease overlap
                # (falling back to >= 1 shared disease only if no peer meets >= 50%).
                filtered_peers: list[tuple[dict[str, Any], int]] = []
                for pr in peer_rows:
                    cnorm = str(pr["norm_name"])
                    if cnorm in allergy_set or cnorm in suspected_ade_set:
                        continue
                    if (cnorm in orig_set and cnorm != orig_norm) or cnorm in washout_name_by_norm:
                        continue
                    cand_dis = set(pr["dis_norms"] or [])
                    shared_dis_cnt = len(target_diseases & cand_dis)
                    filtered_peers.append((dict(pr), shared_dis_cnt))

                if target_diseases:
                    strict_min = max(1, (len(target_diseases) + 1) // 2)
                    strict_peers = [(pr, sc) for pr, sc in filtered_peers if sc >= strict_min]
                    if strict_peers:
                        filtered_peers = strict_peers
                    else:
                        loose_peers = [(pr, sc) for pr, sc in filtered_peers if sc >= 1]
                        if loose_peers:
                            filtered_peers = loose_peers

                filtered_peers.sort(
                    key=lambda item: (
                        -len(item[0]["shared_cats"] or []),
                        -item[1],
                        -int(item[0]["degree"] or 0),
                    )
                )

                options: list[CandidateOption] = [orig_opt]
                for pr, _sc in filtered_peers:
                    cnorm = str(pr["norm_name"])
                    dis_aligned = bool(cond_norms & set(pr["dis_norms"] or []))
                    options.append(
                        CandidateOption(
                            norm_name=cnorm,
                            name=str(pr["name"]),
                            drugbank_id=str(pr["drugbank_id"]),
                            degree=int(pr["degree"] or 0),
                            shared_categories=list(pr["shared_cats"] or []),
                            is_original=False,
                            slot_penalty=0.0,
                            disease_aligned=dis_aligned,
                        )
                    )
                    if len(options) >= max_candidates_per_slot + 1:
                        break
                slots.append(options)

            # 2. Fetch all pairwise InteractionEvents and shared Enzymes among candidates + active washout drugs
            all_cand_norms = sorted({opt.norm_name for slot in slots for opt in slot} | set(washout_norms))

            ddi_rows = conn.execute(
                """
                MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
                WHERE a.norm_name IN $cands AND b.norm_name IN $cands AND a.norm_name < b.norm_name
                OPTIONAL MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
                RETURN a.norm_name AS u, b.norm_name AS v,
                       ie.severity AS severity,
                       collect(DISTINCT e.name) AS effects
                """,
                {"cands": all_cand_norms},
            ).fetchall()

            enz_rows = conn.execute(
                """
                MATCH (a:Drug)-[:METABOLIZED_BY]->(enz:Enzyme)<-[:METABOLIZED_BY]-(b:Drug)
                WHERE a.norm_name IN $cands AND b.norm_name IN $cands AND a.norm_name < b.norm_name
                RETURN a.norm_name AS u, b.norm_name AS v, count(DISTINCT enz) AS shared_enzymes
                """,
                {"cands": all_cand_norms},
            ).fetchall()

            avail_country = normalize_country(country, prefer_k24_available=prefer_k24_available)
            display_country = "ID" if avail_country == "GLOBAL" else avail_country
            avail_by_drug = get_country_availability(
                all_cand_norms,
                country=display_country,
                kb_path=self.kb_path,
                us_db_path=self.us_db_path,
            )

        if avail_country in ("ID", "US"):
            for slot in slots:
                orig_opt = slot[0]
                if orig_opt.norm_name not in avail_by_drug:
                    orig_opt.locally_unavailable = True
                    orig_opt.slot_penalty += LOCAL_UNAVAILABLE_ORIGINAL_PENALTY

        # Precompute symmetric lookup tables
        ddi_info: dict[tuple[str, str], dict[str, Any]] = {}
        pair_weight: dict[tuple[str, str], float] = {}
        pair_effects: dict[tuple[str, str], list[str]] = {}
        pair_enzymes: dict[tuple[str, str], int] = {}

        for r in enz_rows:
            key = (str(r["u"]), str(r["v"]))
            cnt = int(r["shared_enzymes"] or 0)
            pair_enzymes[key] = cnt
            pair_weight[key] = pair_weight.get(key, 0.0) + ENZYME_WEIGHT * cnt

        for r in ddi_rows:
            u, v = str(r["u"]), str(r["v"])
            key = (u, v)
            sev = str(r["severity"] or "Unspecified")
            effs = [str(e) for e in (r["effects"] or []) if e]
            escalated = bool(patient_risk_effects & set(effs))
            w = SEVERITY_WEIGHTS.get(sev, 2.0) + (ESCALATION_PENALTY if escalated else 0.0)
            pair_weight[key] = pair_weight.get(key, 0.0) + w
            pair_effects[key] = effs
            ddi_info[key] = {
                "severity": sev,
                "effective_severity": "Contraindicated (Patient-Escalated)" if escalated else sev,
                "escalated": escalated,
                "effects": effs,
            }

        def _pk(a: str, b: str) -> tuple[str, str]:
            return (a, b) if a < b else (b, a)

        def _evaluate_assignment(chosen: list[CandidateOption]) -> dict[str, Any]:
            ddi_score = 0.0
            enz_total = 0
            slot_pen = 0.0
            conflict_cnt = 0
            escalated_cnt = 0
            eff_pair_counts: dict[str, int] = {}
            remaining_conflicts: list[dict[str, Any]] = []

            for opt in chosen:
                slot_pen += opt.slot_penalty
                if avail_country in ("ID", "US") and not opt.is_original and opt.norm_name not in avail_by_drug:
                    slot_pen += LOCAL_UNAVAILABLE_CAND_PENALTY

            for i in range(len(chosen)):
                for j in range(i + 1, len(chosen)):
                    u_opt, v_opt = chosen[i], chosen[j]
                    k = _pk(u_opt.norm_name, v_opt.norm_name)
                    enz_c = pair_enzymes.get(k, 0)
                    enz_total += enz_c
                    ddi_score += pair_weight.get(k, 0.0)
                    info = ddi_info.get(k)
                    if info is not None:
                        conflict_cnt += 1
                        if info["escalated"]:
                            escalated_cnt += 1
                        for ef in info["effects"]:
                            eff_pair_counts[ef] = eff_pair_counts.get(ef, 0) + 1
                        remaining_conflicts.append(
                            {
                                "drug_a": u_opt.name,
                                "drug_b": v_opt.name,
                                "severity": info["severity"],
                                "effective_severity": info["effective_severity"],
                                "effects": info["effects"],
                                "washout_triggered": False,
                            }
                        )

            # Include pharmacokinetic washout windows from recently discontinued PAST_MED drugs
            for opt in chosen:
                for w_norm in washout_norms:
                    k = _pk(opt.norm_name, w_norm)
                    enz_c = pair_enzymes.get(k, 0)
                    enz_total += enz_c
                    ddi_score += pair_weight.get(k, 0.0)
                    info = ddi_info.get(k)
                    if info is not None:
                        conflict_cnt += 1
                        if info["escalated"]:
                            escalated_cnt += 1
                        for ef in info["effects"]:
                            eff_pair_counts[ef] = eff_pair_counts.get(ef, 0) + 1
                        remaining_conflicts.append(
                            {
                                "drug_a": opt.name,
                                "drug_b": f"{washout_name_by_norm[w_norm]} (washout)",
                                "severity": info["severity"],
                                "effective_severity": info["effective_severity"],
                                "effects": info["effects"],
                                "washout_triggered": True,
                            }
                        )

            converging = sorted([ef for ef, cnt in eff_pair_counts.items() if cnt >= 2])
            swaps = sum(1 for opt in chosen if not opt.is_original)
            total_obj = (
                ddi_score
                + slot_pen
                + CONVERGENCE_PENALTY * len(converging)
                + SWAP_TIEBREAKER * swaps
            )
            return {
                "objective": round(total_obj, 3),
                "ddi_plus_enzyme_score": round(ddi_score + slot_pen, 3),
                "conflict_count": conflict_cnt,
                "escalated_conflict_count": escalated_cnt,
                "converging_adverse_effects": converging,
                "shared_enzyme_total": enz_total,
                "swaps_used": swaps,
                "remaining_conflicts": remaining_conflicts,
            }

        # Baseline (0 swaps)
        baseline_chosen = [slot[0] for slot in slots]
        baseline_eval = _evaluate_assignment(baseline_chosen)

        # Pre-order candidates in each slot (original first, then disease-aligned, then lower avg conflict vs baseline)
        ordered_slots: list[list[CandidateOption]] = []
        for s_idx, slot in enumerate(slots):
            orig = slot[0]
            others = slot[1:]
            def _heur_key(opt: CandidateOption) -> tuple[float, int, int]:
                c_sum = sum(
                    pair_weight.get(_pk(opt.norm_name, slots[j][0].norm_name), 0.0)
                    for j in range(len(slots)) if j != s_idx
                )
                return (c_sum, 0 if opt.disease_aligned else 1, -opt.degree)
            others.sort(key=_heur_key)
            ordered_slots.append([orig] + others)

        def _solve_exact(swap_budget: int, node_limit: int = 250_000) -> dict[str, Any]:
            best_score = baseline_eval["objective"]
            best_choice: list[CandidateOption] = list(baseline_chosen)
            best_eval: dict[str, Any] = dict(baseline_eval)
            nodes_visited = 0

            current: list[CandidateOption] = []
            used_norms: set[str] = set()

            def dfs(idx: int, partial_cost: float, swaps_used: int) -> None:
                nonlocal best_score, best_choice, best_eval, nodes_visited
                if nodes_visited >= node_limit:
                    return
                nodes_visited += 1

                if idx == len(ordered_slots):
                    ev = _evaluate_assignment(current)
                    if ev["objective"] < best_score - 1e-9:
                        best_score = ev["objective"]
                        best_choice = list(current)
                        best_eval = ev
                    return

                for opt in ordered_slots[idx]:
                    if opt.norm_name in used_norms:
                        continue
                    next_swaps = swaps_used + (0 if opt.is_original else 1)
                    if next_swaps > swap_budget:
                        continue

                    added_cost = opt.slot_penalty + (0.0 if opt.is_original else SWAP_TIEBREAKER)
                    if avail_country in ("ID", "US") and not opt.is_original and opt.norm_name not in avail_by_drug:
                        added_cost += LOCAL_UNAVAILABLE_CAND_PENALTY
                    for prev in current:
                        added_cost += pair_weight.get(_pk(opt.norm_name, prev.norm_name), 0.0)
                    for w_norm in washout_norms:
                        added_cost += pair_weight.get(_pk(opt.norm_name, w_norm), 0.0)

                    next_cost = partial_cost + added_cost
                    if next_cost >= best_score - 1e-9:
                        continue

                    current.append(opt)
                    used_norms.add(opt.norm_name)
                    dfs(idx + 1, next_cost, next_swaps)
                    used_norms.remove(opt.norm_name)
                    current.pop()

            dfs(0, 0.0, 0)

            swaps_detail = []
            for orig_opt, new_opt in zip(baseline_chosen, best_choice):
                if not new_opt.is_original:
                    avail_info = avail_by_drug.get(
                        new_opt.norm_name,
                        {
                            "country": display_country,
                            "formulary_source": COUNTRY_META[display_country]["source"],
                            "available": False,
                            "product_count": 0,
                            "lowest_price_idr": None,
                            "marketing_statuses": None,
                            "samples": [],
                            "k24_available": False,
                            "k24_product_count": 0,
                            "k24_lowest_price_idr": None,
                            "k24_samples": [],
                        },
                    )
                    if orig_opt.norm_name in allergy_set or orig_opt.norm_name in suspected_ade_set:
                        swap_reason = "Replaced patient-contraindicated drug"
                    elif orig_opt.locally_unavailable:
                        swap_reason = (
                            f"Not marketed in {COUNTRY_META[avail_country]['label']} — "
                            f"replaced with locally available equivalent"
                        )
                    else:
                        swap_reason = "Lowered pairwise DDI / convergence / enzyme load"
                    swaps_detail.append(
                        {
                            "from_drug": orig_opt.name,
                            "from_norm": orig_opt.norm_name,
                            "from_unavailable_in_country": orig_opt.locally_unavailable,
                            "to_drug": new_opt.name,
                            "to_norm": new_opt.norm_name,
                            "shared_categories": new_opt.shared_categories,
                            "disease_aligned": new_opt.disease_aligned,
                            "formulary_country": avail_country,
                            "formulary_source": avail_info["formulary_source"],
                            "formulary_available": avail_info["available"],
                            "formulary_product_count": avail_info["product_count"],
                            "formulary_marketing_statuses": avail_info.get("marketing_statuses"),
                            "formulary_samples": avail_info["samples"],
                            "k24_available": avail_info["k24_available"],
                            "k24_product_count": avail_info["k24_product_count"],
                            "k24_lowest_price_idr": avail_info["k24_lowest_price_idr"],
                            "k24_samples": avail_info["k24_samples"],
                            "reason": swap_reason,
                        }
                    )

            base_obj = max(baseline_eval["objective"], 1e-6)
            reduction_pct = round(
                max(0.0, (baseline_eval["objective"] - best_eval["objective"]) / base_obj * 100.0),
                1,
            )

            return {
                "budget_label": f"max_{swap_budget}_swap" if swap_budget < len(ordered_slots) else "unconstrained",
                "max_swaps": swap_budget,
                "swaps_used": best_eval["swaps_used"],
                "swaps": swaps_detail,
                "new_regimen": [
                    {"name": o.name, "norm_name": o.norm_name, "is_original": o.is_original}
                    for o in best_choice
                ],
                "objective_score": best_eval["objective"],
                "baseline_score": baseline_eval["objective"],
                "risk_reduction_pct": reduction_pct,
                "conflict_count": best_eval["conflict_count"],
                "escalated_conflict_count": best_eval["escalated_conflict_count"],
                "converging_adverse_effects": best_eval["converging_adverse_effects"],
                "shared_enzyme_total": best_eval["shared_enzyme_total"],
                "remaining_conflicts": best_eval["remaining_conflicts"],
                "search_nodes_visited": nodes_visited,
            }

        budgets = [1, 2, len(ordered_slots)]
        seen_regimens: set[tuple[str, ...]] = set()
        pareto_plans: list[dict[str, Any]] = []
        for b in budgets:
            plan = _solve_exact(b)
            sig = tuple(d["norm_name"] for d in plan["new_regimen"])
            if sig not in seen_regimens:
                seen_regimens.add(sig)
                pareto_plans.append(plan)

        # Record compact AuditTrace in patient store when patient_id is active
        audit_trace = None
        if patient_id and record_audit:
            best_plan = pareto_plans[-1] if pareto_plans else None
            if best_plan and best_plan["swaps"]:
                swap_txt = "; ".join(f"{s['from_drug']}->{s['to_drug']}" for s in best_plan["swaps"])
                summary = (
                    f"Baseline conflicts={baseline_eval['conflict_count']} "
                    f"(escalated={baseline_eval['escalated_conflict_count']}); "
                    f"Best Pareto plan ({best_plan['risk_reduction_pct']}% risk reduction): {swap_txt}"
                )
            else:
                summary = (
                    f"Baseline conflicts={baseline_eval['conflict_count']} "
                    f"(escalated={baseline_eval['escalated_conflict_count']}); no lower-risk swap found."
                )
            audit_trace = self.mgr.record_audit_trace(patient_id, orig_norms, summary)

        return {
            "patient_id": patient_id,
            "country": avail_country,
            "formulary_source": COUNTRY_META[avail_country]["source"],
            "unavailable_in_country": [
                {"name": o.name, "norm_name": o.norm_name}
                for o in baseline_chosen
                if o.locally_unavailable
            ],
            "resolved": resolved,
            "unresolved": unresolved,
            "baseline": {
                "regimen": [
                    {
                        "name": o.name,
                        "norm_name": o.norm_name,
                        "locally_unavailable": o.locally_unavailable,
                    }
                    for o in baseline_chosen
                ],
                **baseline_eval,
            },
            "pareto_plans": pareto_plans,
            "washout_drugs": washout_entries,
            "audit_trace": audit_trace,
        }


if __name__ == "__main__":
    opt = RegimenOptimizer()
    out = opt.optimize_regimen(["Warfarin", "Aspirin", "Amiodarone", "Simvastatin", "Omeprazole"])
    print("Baseline:", out["baseline"]["conflict_count"], "conflicts, score=", out["baseline"]["objective"])
    for p in out["pareto_plans"]:
        print(
            f"Plan ({p['budget_label']}): swaps={p['swaps_used']} -> conflicts={p['conflict_count']}, "
            f"reduction={p['risk_reduction_pct']}%, changes={[(s['from_drug'], s['to_drug']) for s in p['swaps']]}"
        )

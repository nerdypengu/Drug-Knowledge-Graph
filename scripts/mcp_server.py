"""Phase 3+ Dual-Store Polypharmacy, Patient Memory & Drug Repurposing MCP Server.

Exposes the immutable biomedical Relate database (data/polypharmacy.rl, read_only=True)
federated with isolated per-patient episodic Relate stores (data/patients/{patient_id}.rl):
  - Drug & clinical alias resolution
  - CQ1-CQ9 tools with optional patient_id federation (severity escalation & allergy exclusion)
  - 5 new tools:
      * create_or_load_patient_profile
      * upsert_patient_clinical_state
      * get_patient_context_subgraph
      * optimize_full_regimen
      * score_unrecorded_pair_mechanistically
  - Read-only Cypher fallback with parameter binding and LIMIT enforcement
"""

from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import relate
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from formulary_manager import lookup_country_products as _lookup_country_products  # noqa: E402
from mechanistic_scorer import OpenWorldMechanisticScorer  # noqa: E402
from patient_graph_manager import (  # noqa: E402
    CONDITION_RISK_EFFECTS,
    RENAL_IMPAIRMENT_EFFECTS,
    PatientGraphManager,
)
from regimen_optimizer import RegimenOptimizer  # noqa: E402

DEFAULT_DB_PATH = _SCRIPTS_DIR.parent / "data" / "polypharmacy.rl"
MAX_LIMIT = 100
READ_ONLY_HINT = ToolAnnotations(readOnlyHint=True, idempotentHint=True)
MUTATING_HINT = ToolAnnotations(readOnlyHint=False, idempotentHint=False)

_WRITE_KEYWORD_RE = re.compile(
    r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|ALTER|LOAD\s+CSV|CALL\s+\{)\b",
    re.IGNORECASE,
)
_AGGREGATE_FN_RE = re.compile(r"\b(COUNT|SUM|AVG|MIN|MAX|COLLECT)\s*\(", re.IGNORECASE)
_HAS_LIMIT_RE = re.compile(r"\bLIMIT\s+(\d+|\$[A-Za-z_]\w*)\b", re.IGNORECASE)


def get_db_path() -> Path:
    """Resolve the Relate biomedical KB path from RELATE_DB_PATH or default location."""
    env_path = os.environ.get("RELATE_DB_PATH")
    if env_path:
        p = Path(env_path)
        return p if p.is_absolute() else (_SCRIPTS_DIR.parent / p)
    return DEFAULT_DB_PATH


def _get_manager() -> PatientGraphManager:
    return PatientGraphManager(kb_path=get_db_path())


_SCORER_CACHE: dict[Path, OpenWorldMechanisticScorer] = {}


def _get_scorer() -> OpenWorldMechanisticScorer:
    kb = get_db_path()
    scorer = _SCORER_CACHE.get(kb)
    if scorer is None:
        scorer = OpenWorldMechanisticScorer(kb_path=kb)
        _SCORER_CACHE[kb] = scorer
    return scorer


@contextmanager
def open_readonly_db() -> Iterator[relate.Connection]:
    """Open the immutable biomedical Relate store strictly read-only."""
    db_path = get_db_path()
    if not db_path.exists():
        raise FileNotFoundError(f"Relate database not found: {db_path}")
    with relate.connect(str(db_path), read_only=True) as conn:
        yield conn


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def bound_limit(limit: int, default: int = 25) -> int:
    if limit <= 0:
        return default
    return min(limit, MAX_LIMIT)


def resolve_drug_list(conn: relate.Connection, raw_names: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve clinical names or aliases against (:Drug) and (:DrugAlias)-[:ALIAS_OF]->(:Drug)."""
    cleaned = [normalize_text(x) for x in raw_names if x and x.strip()]
    if not cleaned:
        return [], []

    direct_rows = conn.execute(
        """
        MATCH (d:Drug)
        WHERE d.norm_name IN $names
        OPTIONAL MATCH (d)-[:BELONGS_TO]->(c:TherapeuticCategory)
        RETURN d.norm_name AS norm_name, d.name AS name, d.drugbank_id AS drugbank_id,
               d.status AS status, d.degree AS degree,
               collect(DISTINCT c.name) AS categories
        LIMIT $limit
        """,
        {"names": cleaned, "limit": len(cleaned)},
    ).fetchall()

    resolved_map: dict[str, dict[str, Any]] = {r["norm_name"]: dict(r) for r in direct_rows}
    remaining = [n for n in cleaned if n not in resolved_map]

    alias_map: dict[str, str] = {}
    if remaining:
        alias_rows = conn.execute(
            """
            MATCH (a:DrugAlias)-[:ALIAS_OF]->(d:Drug)
            WHERE a.norm_name IN $names
            OPTIONAL MATCH (d)-[:BELONGS_TO]->(c:TherapeuticCategory)
            RETURN a.norm_name AS alias, d.norm_name AS norm_name, d.name AS name,
                   d.drugbank_id AS drugbank_id, d.status AS status, d.degree AS degree,
                   collect(DISTINCT c.name) AS categories
            LIMIT $limit
            """,
            {"names": remaining, "limit": len(remaining)},
        ).fetchall()
        for r in alias_rows:
            alias = r["alias"]
            alias_map[alias] = r["norm_name"]
            if r["norm_name"] not in resolved_map:
                resolved_map[r["norm_name"]] = {
                    "norm_name": r["norm_name"],
                    "name": r["name"],
                    "drugbank_id": r["drugbank_id"],
                    "status": r["status"],
                    "degree": r["degree"],
                    "categories": r["categories"],
                }

    resolved_items: list[dict[str, Any]] = []
    seen_norms: set[str] = set()
    unresolved: list[str] = []
    for orig, norm in zip(raw_names, cleaned):
        canon = alias_map.get(norm, norm)
        if canon in resolved_map:
            if canon not in seen_norms:
                seen_norms.add(canon)
                item = dict(resolved_map[canon])
                item["input_name"] = orig
                resolved_items.append(item)
        else:
            unresolved.append(orig)
    return resolved_items, unresolved


def _norm_codes(resolved: list[dict[str, Any]]) -> list[str]:
    return [str(r["norm_name"]) for r in resolved]


def _resolve_drugs_with_optional_patient(
    drugs: list[str] | None, patient_id: str | None
) -> tuple[list[str], PatientGraphManager | None, Any | None]:
    """Pull active drugs from patient store if drugs is omitted and patient_id is provided."""
    if not patient_id:
        return list(drugs or []), None, None
    mgr = _get_manager()
    ctx = mgr.get_federated_context(patient_id)
    effective_drugs = list(drugs) if drugs else list(ctx.interactive_drug_norms)
    return effective_drugs, mgr, ctx


mcp = MCPServer("polypharmacy-relate-auditor")


@mcp.tool(annotations=READ_ONLY_HINT)
def resolve_drugs(drug_names: list[str]) -> dict[str, Any]:
    """Resolve drug names or clinical synonyms (e.g., Aspirin) to canonical Drug nodes."""
    with open_readonly_db() as conn:
        resolved, unresolved = resolve_drug_list(conn, drug_names)
        return {"resolved": resolved, "unresolved": unresolved}


@mcp.tool(annotations=READ_ONLY_HINT)
def check_direct_conflicts(
    drugs: list[str] | None = None,
    limit: int = 50,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ1: Audit direct pairwise DDIs and mechanisms (with optional patient_id severity escalation)."""
    capped = bound_limit(limit, default=50)
    eff_drugs, mgr, ctx = _resolve_drugs_with_optional_patient(drugs, patient_id)
    with open_readonly_db() as conn:
        resolved, unresolved = resolve_drug_list(conn, eff_drugs)
        norms = _norm_codes(resolved)
        if len(norms) < 2:
            return {"patient_id": patient_id, "resolved": resolved, "unresolved": unresolved, "conflict_count": 0, "conflicts": []}

        rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name < b.norm_name
            MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
            OPTIONAL MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
            RETURN a.norm_name AS norm_a, a.name AS drug_a,
                   b.norm_name AS norm_b, b.name AS drug_b, ie.severity AS severity,
                   ie.is_generic_only AS is_generic_only,
                   collect(DISTINCT m.type) AS mechanisms,
                   collect(DISTINCT e.name) AS adverse_effects,
                   ie.description AS description
            ORDER BY drug_a, drug_b
            LIMIT $limit
            """,
            {"drugs": norms, "limit": capped},
        ).fetchall()

        conflicts = [dict(r) for r in rows]
        if mgr is not None and patient_id:
            conflicts = mgr.evaluate_conflict_escalations(patient_id, conflicts)
        else:
            for c in conflicts:
                c["escalated"] = False
                c["effective_severity"] = c.get("severity") or "Unspecified"
                c["escalation_triggers"] = []

        washout_set = set(ctx.washout_drug_norms) if ctx is not None else set()
        for c in conflicts:
            w_hits = [n for n in (str(c.get("norm_a") or ""), str(c.get("norm_b") or "")) if n in washout_set]
            c["washout_triggered"] = bool(w_hits)
            c["washout_drugs"] = w_hits

        return {
            "patient_id": patient_id,
            "resolved": resolved,
            "unresolved": unresolved,
            "conflict_count": len(conflicts),
            "escalated_count": sum(1 for c in conflicts if c.get("effective_severity") == "Contraindicated (Patient-Escalated)"),
            "conflicts": conflicts,
        }


@mcp.tool(annotations=READ_ONLY_HINT)
def find_toxicity_convergence(
    drugs: list[str] | None = None,
    min_pairs: int = 2,
    limit: int = 25,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ2: Find AdverseEffect nodes triggered by >= min_pairs overlapping drug pairs."""
    capped = bound_limit(limit, default=25)
    min_p = max(1, min_pairs)
    eff_drugs, _mgr, ctx = _resolve_drugs_with_optional_patient(drugs, patient_id)
    with open_readonly_db() as conn:
        resolved, unresolved = resolve_drug_list(conn, eff_drugs)
        norms = _norm_codes(resolved)
        if len(norms) < 2:
            return {"patient_id": patient_id, "resolved": resolved, "unresolved": unresolved, "convergences": []}

        rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name < b.norm_name
            MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
            MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
            WITH e.name AS adverse_effect,
                 collect(DISTINCT a.name + ' + ' + b.name) AS pairs,
                 collect(DISTINCT m.type) AS mechanisms
            WHERE size(pairs) >= $min_pairs
            RETURN adverse_effect, size(pairs) AS pair_count, pairs, mechanisms
            ORDER BY pair_count DESC, adverse_effect
            LIMIT $limit
            """,
            {"drugs": norms, "min_pairs": min_p, "limit": capped},
        ).fetchall()

        risk_set: set[str] = set()
        if ctx is not None:
            risk_set |= set(ctx.prior_adverse_effect_names)
            for cn in ctx.condition_norms:
                risk_set |= CONDITION_RISK_EFFECTS.get(cn, set())
            if ctx.egfr is not None and float(ctx.egfr) < 60.0:
                risk_set |= RENAL_IMPAIRMENT_EFFECTS

        convergences = []
        for r in rows:
            item = dict(r)
            item["patient_risk_match"] = item["adverse_effect"] in risk_set
            convergences.append(item)

        return {
            "patient_id": patient_id,
            "resolved": resolved,
            "unresolved": unresolved,
            "convergences": convergences,
        }


@mcp.tool(annotations=READ_ONLY_HINT)
def detect_regimen_bottleneck(
    drugs: list[str] | None = None,
    limit: int = 10,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ3: Rank drugs in a regimen by intra-regimen conflict degree to find the top bottleneck."""
    capped = bound_limit(limit, default=10)
    eff_drugs, _mgr, _ctx = _resolve_drugs_with_optional_patient(drugs, patient_id)
    with open_readonly_db() as conn:
        resolved, unresolved = resolve_drug_list(conn, eff_drugs)
        norms = _norm_codes(resolved)
        if len(norms) < 2:
            return {"patient_id": patient_id, "resolved": resolved, "unresolved": unresolved, "ranking": []}

        rows = conn.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name <> b.norm_name
            RETURN a.name AS drug, a.norm_name AS norm_name,
                   count(DISTINCT b) AS regimen_conflicts,
                   a.degree AS global_degree
            ORDER BY regimen_conflicts DESC, global_degree DESC
            LIMIT $limit
            """,
            {"drugs": norms, "limit": capped},
        ).fetchall()
        return {
            "patient_id": patient_id,
            "resolved": resolved,
            "unresolved": unresolved,
            "top_bottleneck": dict(rows[0]) if rows else None,
            "ranking": [dict(r) for r in rows],
        }


@mcp.tool(annotations=READ_ONLY_HINT)
def find_conflict_free_alternatives(
    target_drug: str,
    remaining_drugs: list[str] | None = None,
    min_global_degree: int = 10,
    include_lowest_conflict_fallback: bool = True,
    limit: int = 10,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ4: Find same-TherapeuticCategory approved substitutes (Closed-World + patient safety guarded)."""
    capped = bound_limit(limit, default=10)
    min_deg = max(1, min_global_degree)

    excluded_norms: set[str] = set()
    rem_input = list(remaining_drugs or [])
    if patient_id:
        mgr = _get_manager()
        ctx = mgr.get_federated_context(patient_id)
        excluded_norms = set(ctx.allergy_drug_norms) | set(ctx.suspected_ade_drug_norms)
        if not rem_input:
            rem_input = list(ctx.interactive_drug_norms)

    with open_readonly_db() as conn:
        target_res, target_unres = resolve_drug_list(conn, [target_drug])
        others_res, others_unres = resolve_drug_list(conn, rem_input)
        if not target_res:
            return {
                "patient_id": patient_id,
                "target_resolved": None,
                "unresolved": target_unres + others_unres,
                "zero_conflict_substitutes": [],
                "lowest_conflict_fallback": [],
            }

        target_norm = str(target_res[0]["norm_name"])
        other_norms = [str(r["norm_name"]) for r in others_res if r["norm_name"] != target_norm]

        zero_rows = conn.execute(
            """
            MATCH (target:Drug {norm_name: $target})-[:BELONGS_TO]->(cat:TherapeuticCategory)<-[:BELONGS_TO]-(cand:Drug)
            WHERE cand.norm_name <> $target
              AND cand.status = $status
              AND cand.degree >= $min_deg
              AND NOT cand.norm_name IN $excluded
              AND NOT EXISTS {
                  MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(o:Drug)
                  WHERE o.norm_name IN $others
              }
            RETURN cand.name AS substitute, cand.norm_name AS norm_name,
                   collect(DISTINCT cat.name) AS shared_categories,
                   cand.degree AS global_degree
            ORDER BY global_degree DESC, substitute
            LIMIT $limit
            """,
            {
                "target": target_norm,
                "status": "approved",
                "min_deg": min_deg,
                "excluded": sorted(excluded_norms),
                "others": other_norms,
                "limit": capped,
            },
        ).fetchall()

        fallback_rows: list[dict[str, Any]] = []
        if not zero_rows and include_lowest_conflict_fallback and other_norms:
            fb = conn.execute(
                """
                MATCH (target:Drug {norm_name: $target})-[:BELONGS_TO]->(cat:TherapeuticCategory)<-[:BELONGS_TO]-(cand:Drug)
                WHERE cand.norm_name <> $target
                  AND cand.status = $status
                  AND cand.degree >= $min_deg
                  AND NOT cand.norm_name IN $excluded
                OPTIONAL MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(o:Drug)
                WHERE o.norm_name IN $others
                WITH cand, collect(DISTINCT cat.name) AS shared_categories,
                     collect(DISTINCT o.name) AS conflicting_drugs
                RETURN cand.name AS substitute, cand.norm_name AS norm_name,
                       shared_categories, size(conflicting_drugs) AS conflict_count,
                       conflicting_drugs, cand.degree AS global_degree
                ORDER BY conflict_count ASC, global_degree DESC, substitute
                LIMIT $limit
                """,
                {
                    "target": target_norm,
                    "status": "approved",
                    "min_deg": min_deg,
                    "excluded": sorted(excluded_norms),
                    "others": other_norms,
                    "limit": capped,
                },
            ).fetchall()
            fallback_rows = [dict(r) for r in fb]

        sub_norms = sorted(
            {str(r["norm_name"]) for r in zero_rows} | {str(r["norm_name"]) for r in fallback_rows}
        )
        k24_map: dict[str, dict[str, Any]] = {}
        if sub_norms:
            k24_rows = conn.execute(
                """
                MATCH (lp:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug)
                WHERE d.norm_name IN $norms
                RETURN d.norm_name AS norm_name, lp.product_name AS product_name,
                       lp.price_idr AS price_idr, lp.unit AS unit,
                       lp.availability AS availability, lp.brand AS brand
                ORDER BY lp.price_idr ASC
                """,
                {"norms": sub_norms},
            ).fetchall()
            for r in k24_rows:
                dn = str(r["norm_name"])
                ent = k24_map.setdefault(
                    dn,
                    {"k24_available": True, "k24_product_count": 0, "k24_lowest_price_idr": None, "k24_samples": []},
                )
                ent["k24_product_count"] += 1
                p = r.get("price_idr")
                if p is not None and p > 0 and (ent["k24_lowest_price_idr"] is None or p < ent["k24_lowest_price_idr"]):
                    ent["k24_lowest_price_idr"] = int(p)
                if len(ent["k24_samples"]) < 3:
                    ent["k24_samples"].append(dict(r))

        def _attach_k24(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            out = []
            for row in rows:
                item = dict(row)
                info = k24_map.get(
                    str(item["norm_name"]),
                    {"k24_available": False, "k24_product_count": 0, "k24_lowest_price_idr": None, "k24_samples": []},
                )
                item.update(info)
                out.append(item)
            return out

        return {
            "patient_id": patient_id,
            "target_resolved": target_res[0],
            "remaining_resolved": others_res,
            "unresolved": target_unres + others_unres,
            "excluded_by_patient_safety": sorted(excluded_norms),
            "closed_world_guard": {"required_status": "approved", "min_global_degree": min_deg},
            "zero_conflict_substitutes": _attach_k24([dict(r) for r in zero_rows]),
            "lowest_conflict_fallback": _attach_k24(fallback_rows),
        }


@mcp.tool(annotations=READ_ONLY_HINT)
def audit_dietary_conflicts(
    drugs: list[str] | None = None,
    foods_or_supplements: list[str] | None = None,
    limit: int = 50,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ5: Flag FoodOrSupplement conflicts across the medication regimen."""
    capped = bound_limit(limit, default=50)
    eff_drugs, _mgr, _ctx = _resolve_drugs_with_optional_patient(drugs, patient_id)
    with open_readonly_db() as conn:
        resolved, unresolved = resolve_drug_list(conn, eff_drugs)
        norms = _norm_codes(resolved)
        if not norms:
            return {"patient_id": patient_id, "resolved": resolved, "unresolved": unresolved, "dietary_flags": []}

        if foods_or_supplements:
            food_filters = [normalize_text(f) for f in foods_or_supplements if f and f.strip()]
            rows = conn.execute(
                """
                MATCH (d:Drug)-[rel:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement)
                WHERE d.norm_name IN $drugs AND toLower(f.name) IN $foods
                RETURN d.name AS drug, f.name AS food_or_supplement, rel.description AS description
                ORDER BY d.name, f.name
                LIMIT $limit
                """,
                {"drugs": norms, "foods": food_filters, "limit": capped},
            ).fetchall()
        else:
            rows = conn.execute(
                """
                MATCH (d:Drug)-[rel:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement)
                WHERE d.norm_name IN $drugs
                RETURN d.name AS drug, f.name AS food_or_supplement, rel.description AS description
                ORDER BY d.name, f.name
                LIMIT $limit
                """,
                {"drugs": norms, "limit": capped},
            ).fetchall()

        return {
            "patient_id": patient_id,
            "resolved": resolved,
            "unresolved": unresolved,
            "flag_count": len(rows),
            "dietary_flags": [dict(r) for r in rows],
        }


@mcp.tool(annotations=READ_ONLY_HINT)
def find_shared_target_repurposing(
    disease_query: str | None = None,
    target_drug: str | None = None,
    safe_for_regimen: list[str] | None = None,
    min_global_degree: int = 10,
    limit: int = 10,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ6-CQ8: Target-based cross-class discovery and polypharmacy-safe repurposing."""
    capped = bound_limit(limit, default=10)
    min_deg = max(1, min_global_degree)

    excluded_norms: set[str] = set()
    regimen_input = list(safe_for_regimen or [])
    if patient_id:
        mgr = _get_manager()
        ctx = mgr.get_federated_context(patient_id)
        excluded_norms = set(ctx.allergy_drug_norms) | set(ctx.suspected_ade_drug_norms)
        if not regimen_input:
            regimen_input = list(ctx.interactive_drug_norms)

    with open_readonly_db() as conn:
        if disease_query and disease_query.strip():
            dis_q = normalize_text(disease_query)
            reg_norms: list[str] = []
            reg_unresolved: list[str] = []
            if regimen_input:
                reg_res, reg_unresolved = resolve_drug_list(conn, regimen_input)
                reg_norms = _norm_codes(reg_res)

            if reg_norms:
                rows = conn.execute(
                    """
                    MATCH (known:Drug)-[:INDICATED_FOR]->(dis:Disease)
                    WHERE dis.norm_name CONTAINS $disease
                    MATCH (known)-[:TARGETS]->(t:Target)<-[:TARGETS]-(cand:Drug)
                    WHERE cand.status = $status
                      AND cand.degree >= $min_deg
                      AND NOT cand.norm_name IN $excluded
                      AND NOT (cand)-[:INDICATED_FOR]->(dis)
                      AND NOT EXISTS {
                          MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(reg:Drug)
                          WHERE reg.norm_name IN $regimen
                      }
                    RETURN cand.name AS candidate, cand.degree AS global_degree,
                           count(DISTINCT t) AS shared_targets,
                           collect(DISTINCT dis.name) AS matched_diseases,
                           collect(DISTINCT known.name) AS bridge_drugs,
                           collect(DISTINCT t.bioentity_id) AS target_ids
                    ORDER BY shared_targets DESC, global_degree DESC
                    LIMIT $limit
                    """,
                    {
                        "disease": dis_q,
                        "status": "approved",
                        "min_deg": min_deg,
                        "excluded": sorted(excluded_norms),
                        "regimen": reg_norms,
                        "limit": capped,
                    },
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    MATCH (known:Drug)-[:INDICATED_FOR]->(dis:Disease)
                    WHERE dis.norm_name CONTAINS $disease
                    MATCH (known)-[:TARGETS]->(t:Target)<-[:TARGETS]-(cand:Drug)
                    WHERE cand.status = $status
                      AND cand.degree >= $min_deg
                      AND NOT cand.norm_name IN $excluded
                      AND NOT (cand)-[:INDICATED_FOR]->(dis)
                    RETURN cand.name AS candidate, cand.degree AS global_degree,
                           count(DISTINCT t) AS shared_targets,
                           collect(DISTINCT dis.name) AS matched_diseases,
                           collect(DISTINCT known.name) AS bridge_drugs,
                           collect(DISTINCT t.bioentity_id) AS target_ids
                    ORDER BY shared_targets DESC, global_degree DESC
                    LIMIT $limit
                    """,
                    {
                        "disease": dis_q,
                        "status": "approved",
                        "min_deg": min_deg,
                        "excluded": sorted(excluded_norms),
                        "limit": capped,
                    },
                ).fetchall()

            return {
                "patient_id": patient_id,
                "mode": "polypharmacy_safe_repurposing" if reg_norms else "guilt_by_target_repurposing",
                "disease_query": disease_query,
                "regimen_unresolved": reg_unresolved,
                "excluded_by_patient_safety": sorted(excluded_norms),
                "candidates": [dict(r) for r in rows],
            }

        if target_drug and target_drug.strip():
            t_res, t_unres = resolve_drug_list(conn, [target_drug])
            if not t_res:
                return {"mode": "cross_class_shared_targets", "unresolved": t_unres, "matches": []}
            tnorm = str(t_res[0]["norm_name"])
            rows = conn.execute(
                """
                MATCH (d1:Drug {norm_name: $drug})-[:TARGETS]->(t:Target)<-[:TARGETS]-(d2:Drug)
                WHERE d2.norm_name <> $drug
                  AND d2.status = $status
                  AND NOT d2.norm_name IN $excluded
                  AND NOT EXISTS {
                      MATCH (d1)-[:BELONGS_TO]->(:TherapeuticCategory)<-[:BELONGS_TO]-(d2)
                  }
                RETURN d2.name AS peer_drug, d2.degree AS global_degree,
                       count(DISTINCT t) AS shared_targets,
                       collect(DISTINCT t.bioentity_id) AS target_ids
                ORDER BY shared_targets DESC, global_degree DESC
                LIMIT $limit
                """,
                {"drug": tnorm, "status": "approved", "excluded": sorted(excluded_norms), "limit": capped},
            ).fetchall()
            return {
                "patient_id": patient_id,
                "mode": "cross_class_shared_targets",
                "target_drug": t_res[0],
                "matches": [dict(r) for r in rows],
            }

        return {"error": "Provide either disease_query or target_drug."}


@mcp.tool(annotations=READ_ONLY_HINT)
def explain_enzyme_collisions(
    drugs: list[str] | None = None,
    limit: int = 25,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """CQ9: Identify shared metabolic Enzymes (BE*) across interacting pairs in a regimen."""
    capped = bound_limit(limit, default=25)
    eff_drugs, _mgr, _ctx = _resolve_drugs_with_optional_patient(drugs, patient_id)
    with open_readonly_db() as conn:
        resolved, unresolved = resolve_drug_list(conn, eff_drugs)
        norms = _norm_codes(resolved)
        if len(norms) < 2:
            return {"patient_id": patient_id, "resolved": resolved, "unresolved": unresolved, "collisions": []}

        rows = conn.execute(
            """
            MATCH (a:Drug)-[:METABOLIZED_BY]->(enz:Enzyme)<-[:METABOLIZED_BY]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name < b.norm_name
              AND EXISTS {
                  MATCH (a)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(b)
              }
            RETURN a.name AS drug_a, b.name AS drug_b,
                   count(DISTINCT enz) AS shared_enzymes,
                   collect(DISTINCT enz.bioentity_id) AS enzyme_ids
            ORDER BY shared_enzymes DESC, drug_a, drug_b
            LIMIT $limit
            """,
            {"drugs": norms, "limit": capped},
        ).fetchall()
        return {
            "patient_id": patient_id,
            "resolved": resolved,
            "unresolved": unresolved,
            "collisions": [dict(r) for r in rows],
        }


# ----------------------------------------------------------------------
# 5 New Dual-Store Patient Memory, Optimization & Open-World Scorer Tools
# ----------------------------------------------------------------------


@mcp.tool(annotations=MUTATING_HINT)
def create_or_load_patient_profile(
    patient_id: str,
    display_name: str | None = None,
    age: int | None = None,
    egfr: float | None = None,
    doctor_id: str | None = None,
    doctor_name: str | None = None,
) -> dict[str, Any]:
    """Create or open a per-patient Relate graph (data/patients/{patient_id}.rl) and return longitudinal state."""
    mgr = _get_manager()
    return mgr.create_or_load_patient(
        patient_id=patient_id,
        display_name=display_name,
        age=age,
        egfr=egfr,
        doctor_id=doctor_id,
        doctor_name=doctor_name,
    )


@mcp.tool(annotations=MUTATING_HINT)
def upsert_patient_clinical_state(
    patient_id: str,
    add_drugs: list[str | dict[str, Any]] | None = None,
    remove_drugs: list[str | dict[str, Any]] | None = None,
    conditions: list[str] | None = None,
    remove_conditions: list[str] | None = None,
    prior_adverse_effects: list[str | dict[str, Any]] | None = None,
    allergies: list[str | dict[str, Any]] | None = None,
    egfr: float | None = None,
    age: int | None = None,
    turn: int = 1,
    drug_reason: str | None = None,
    doctor_id: str | None = None,
    doctor_name: str | None = None,
    stop_reason: str | None = None,
    stop_outcome: str | None = None,
    stopped_at: str | None = None,
) -> dict[str, Any]:
    """Ground free-text drugs, conditions, ADEs, and allergies against polypharmacy.rl and commit to patient store."""
    mgr = _get_manager()
    return mgr.upsert_clinical_state(
        patient_id=patient_id,
        add_drugs=add_drugs,
        remove_drugs=remove_drugs,
        conditions=conditions,
        remove_conditions=remove_conditions,
        prior_adverse_effects=prior_adverse_effects,
        allergies=allergies,
        egfr=egfr,
        age=age,
        turn=turn,
        drug_reason=drug_reason,
        doctor_id=doctor_id,
        doctor_name=doctor_name,
        stop_reason=stop_reason,
        stop_outcome=stop_outcome,
        stopped_at=stopped_at,
    )


@mcp.tool(annotations=READ_ONLY_HINT)
def get_patient_context_subgraph(patient_id: str) -> dict[str, Any]:
    """Export the patient's clinical nodes, relationships, federated escalations, and latest AuditTrace as JSON."""
    mgr = _get_manager()
    return mgr.get_patient_context_subgraph(patient_id=patient_id)


@mcp.tool(annotations=MUTATING_HINT)
def optimize_full_regimen(
    patient_id: str | None = None,
    drugs: list[str] | None = None,
    min_global_degree: int = 10,
    max_candidates_per_slot: int = 10,
    prefer_k24_available: bool = False,
    country: str | None = None,
) -> dict[str, Any]:
    """Run exact multi-slot Pareto optimization federated with a pluggable country formulary ('ID', 'US', or 'GLOBAL')."""
    opt = RegimenOptimizer(kb_path=get_db_path())
    return opt.optimize_regimen(
        drugs=drugs,
        patient_id=patient_id,
        min_global_degree=min_global_degree,
        max_candidates_per_slot=max_candidates_per_slot,
        record_audit=bool(patient_id),
        prefer_k24_available=prefer_k24_available,
        country=country,
    )


@mcp.tool(annotations=READ_ONLY_HINT)
def lookup_country_products(
    drug_names: list[str],
    country: str = "ID",
    in_stock_only: bool = True,
    limit: int = 10,
) -> dict[str, Any]:
    """Look up marketed commercial drug products in Indonesia ('ID': Apotek K24) or the United States ('US': openFDA Drugs@FDA)."""
    return _lookup_country_products(
        drug_names=drug_names,
        country=country,
        in_stock_only=in_stock_only,
        limit=bound_limit(limit, default=10),
        kb_path=get_db_path(),
    )


@mcp.tool(annotations=READ_ONLY_HINT)
def lookup_indonesian_k24_products(
    drug_names: list[str],
    in_stock_only: bool = True,
    limit: int = 10,
) -> dict[str, Any]:
    """Look up commercial Indonesian Apotek K24 products, IDR prices, dosages, and BPOM/KFA codes for DrugBank drugs."""
    return _lookup_country_products(
        drug_names=drug_names,
        country="ID",
        in_stock_only=in_stock_only,
        limit=bound_limit(limit, default=10),
        kb_path=get_db_path(),
    )


@mcp.tool(annotations=READ_ONLY_HINT)
def score_unrecorded_pair_mechanistically(
    drug_a: str,
    drug_b: str,
    threshold: float = 0.50,
) -> dict[str, Any]:
    """Evaluate a drug pair using the calibrated non-DDI mechanistic scorer and cite Enzyme/Target paths."""
    scorer = _get_scorer()
    return scorer.score_pair(drug_a=drug_a, drug_b=drug_b, threshold=threshold)


@mcp.tool(annotations=READ_ONLY_HINT)
def run_readonly_cypher(
    cypher: str,
    params: dict[str, Any] | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Fallback read-only Cypher query when specialized CQ tools do not cover the question.

    Schema:
      Nodes: Drug(norm_name,name,drugbank_id,status,degree), DrugAlias(norm_name),
             InteractionEvent(pair_key,description,severity,is_generic_only),
             AdverseEffect(name), Mechanism(type), TherapeuticCategory(name),
             FoodOrSupplement(name), Target(bioentity_id), Enzyme(bioentity_id), Disease(norm_name,name),
             LocalProduct(sku,product_name,price_idr,unit,availability,brand,composition,dosage,packaging,bpom_reg_no,kfa_code,is_combination)
      Rels:  (Drug)-[:PARTICIPATES_IN]->(InteractionEvent),
             (InteractionEvent)-[:CAUSES_EFFECT]->(AdverseEffect),
             (InteractionEvent)-[:HAS_MECHANISM]->(Mechanism),
             (Drug)-[:BELONGS_TO]->(TherapeuticCategory),
             (Drug)-[:INTERACTS_WITH_FOOD {description}]->(FoodOrSupplement),
             (Drug)-[:TARGETS]->(Target), (Drug)-[:METABOLIZED_BY]->(Enzyme),
             (Drug)-[:INDICATED_FOR]->(Disease), (DrugAlias)-[:ALIAS_OF]->(Drug),
             (LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(Drug)
    """
    query = cypher.strip()
    if not query:
        raise ToolError("Cypher query cannot be empty.")
    if _WRITE_KEYWORD_RE.search(query):
        raise ToolError("Write/mutation clauses are forbidden on this read-only server.")

    capped = bound_limit(limit, default=50)
    bound_params = dict(params or {})

    # Enforce LIMIT on non-aggregate queries if omitted
    is_aggregate = bool(_AGGREGATE_FN_RE.search(query))
    if not is_aggregate and not _HAS_LIMIT_RE.search(query):
        query = f"{query.rstrip(';')} LIMIT $__mcp_limit"
        bound_params["__mcp_limit"] = capped

    with open_readonly_db() as conn:
        rows = conn.execute(query, bound_params).fetchall()
        return {"row_count": len(rows), "rows": [dict(r) for r in rows[:capped]]}


if __name__ == "__main__":
    mcp.run(transport="stdio")

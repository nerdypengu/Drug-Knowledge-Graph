"""End-to-end stdio smoke tests for scripts/mcp_server.py."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

SERVER_SCRIPT = Path(__file__).resolve().parent / "mcp_server.py"
HERO_REGIMEN = ["Warfarin", "Aspirin", "Amiodarone", "Simvastatin", "Omeprazole"]


def parse_tool_json(result: object) -> dict:
    # MCP tool calls return CallToolResult with .content list of TextContent
    texts = [getattr(c, "text", "") for c in getattr(result, "content", [])]
    joined = "\n".join(t for t in texts if t)
    return json.loads(joined)


async def run_tests() -> None:
    tmp_patients = Path(tempfile.mkdtemp(prefix="mcp_patients_test_"))
    env = dict(os.environ)
    env["RELATE_PATIENTS_DIR"] = str(tmp_patients)

    try:
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(SERVER_SCRIPT)],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                tools_resp = await session.list_tools()
                tool_names = {t.name for t in tools_resp.tools}
                expected = {
                    "resolve_drugs",
                    "check_direct_conflicts",
                    "find_toxicity_convergence",
                    "detect_regimen_bottleneck",
                    "find_conflict_free_alternatives",
                    "audit_dietary_conflicts",
                    "find_shared_target_repurposing",
                    "explain_enzyme_collisions",
                    "run_readonly_cypher",
                    "create_or_load_patient_profile",
                    "upsert_patient_clinical_state",
                    "get_patient_context_subgraph",
                    "optimize_full_regimen",
                    "score_unrecorded_pair_mechanistically",
                }
                assert expected.issubset(tool_names), f"Missing tools: {expected - tool_names}"
                print(f"[PASS] list_tools -> {len(tool_names)} tools registered")

                # 1. Alias resolution + unresolved detection
                r_res = parse_tool_json(
                    await session.call_tool("resolve_drugs", {"drug_names": [*HERO_REGIMEN, "FakeDrugXYZ"]})
                )
                assert len(r_res["resolved"]) == 5
                assert r_res["unresolved"] == ["FakeDrugXYZ"]
                print("[PASS] resolve_drugs -> 5 resolved (Aspirin->Acetylsalicylic acid), 1 unresolved")

                # 2. CQ1 Direct conflicts
                r_cq1 = parse_tool_json(
                    await session.call_tool("check_direct_conflicts", {"drugs": HERO_REGIMEN, "limit": 25})
                )
                assert r_cq1["conflict_count"] == 9, r_cq1
                print(f"[PASS] CQ1 check_direct_conflicts -> {r_cq1['conflict_count']} pairs")

                # 3. CQ2 Cumulative toxicity convergence
                r_cq2 = parse_tool_json(
                    await session.call_tool("find_toxicity_convergence", {"drugs": HERO_REGIMEN, "min_pairs": 2})
                )
                eff_names = {c["adverse_effect"] for c in r_cq2["convergences"]}
                assert "Bleeding / Anticoagulation" in eff_names
                assert "Drug Accumulation / Toxicity Risk" in eff_names
                print(f"[PASS] CQ2 find_toxicity_convergence -> {sorted(eff_names)}")

                # 4. CQ3 Bottleneck detection
                r_cq3 = parse_tool_json(
                    await session.call_tool("detect_regimen_bottleneck", {"drugs": HERO_REGIMEN})
                )
                assert r_cq3["top_bottleneck"]["drug"] == "Amiodarone"
                print(f"[PASS] CQ3 detect_regimen_bottleneck -> {r_cq3['top_bottleneck']}")

                # 5. CQ4 Conflict-free substitute (Amiodarone) + lowest-conflict fallback (Omeprazole)
                r_cq4_a = parse_tool_json(
                    await session.call_tool(
                        "find_conflict_free_alternatives",
                        {"target_drug": "Amiodarone", "remaining_drugs": ["Warfarin", "Aspirin", "Simvastatin", "Omeprazole"]},
                    )
                )
                subs_a = {s["substitute"] for s in r_cq4_a["zero_conflict_substitutes"]}
                assert {"Dofetilide", "Bretylium", "Ibutilide"}.issubset(subs_a), subs_a
                r_cq4_o = parse_tool_json(
                    await session.call_tool(
                        "find_conflict_free_alternatives",
                        {"target_drug": "Omeprazole", "remaining_drugs": ["Warfarin", "Aspirin", "Amiodarone", "Simvastatin"]},
                    )
                )
                assert len(r_cq4_o["zero_conflict_substitutes"]) == 0
                assert r_cq4_o["lowest_conflict_fallback"][0]["substitute"] == "Dexlansoprazole"
                print(f"[PASS] CQ4 substitutes -> Amiodarone: {sorted(subs_a)}; Omeprazole fallback: Dexlansoprazole")

                # 6. CQ5 Dietary audit
                r_cq5 = parse_tool_json(
                    await session.call_tool(
                        "audit_dietary_conflicts",
                        {"drugs": HERO_REGIMEN, "foods_or_supplements": ["Grapefruit", "Alcohol", "St. John's Wort", "Vitamin K"]},
                    )
                )
                assert r_cq5["flag_count"] == 7, r_cq5
                print(f"[PASS] CQ5 audit_dietary_conflicts -> {r_cq5['flag_count']} flags")

                # 7. CQ6-CQ8 Target repurposing
                r_cq6 = parse_tool_json(
                    await session.call_tool("find_shared_target_repurposing", {"target_drug": "Aripiprazole", "limit": 3})
                )
                assert len(r_cq6["matches"]) == 3
                r_cq7 = parse_tool_json(
                    await session.call_tool("find_shared_target_repurposing", {"disease_query": "Hypertension", "limit": 5})
                )
                assert len(r_cq7["candidates"]) == 5
                r_cq8 = parse_tool_json(
                    await session.call_tool(
                        "find_shared_target_repurposing",
                        {"disease_query": "Hypertension", "safe_for_regimen": HERO_REGIMEN, "limit": 5},
                    )
                )
                assert len(r_cq8["candidates"]) == 5
                assert r_cq8["candidates"][0]["candidate"] == "Scopolamine"
                print("[PASS] CQ6-CQ8 find_shared_target_repurposing -> all 3 modes verified")

                # 8. CQ9 Enzyme collision explanation
                r_cq9 = parse_tool_json(
                    await session.call_tool(
                        "explain_enzyme_collisions",
                        {"drugs": ["Ketoconazole", "Phenobarbital", "Rifampicin"]},
                    )
                )
                assert len(r_cq9["collisions"]) >= 2
                print(f"[PASS] CQ9 explain_enzyme_collisions -> {len(r_cq9['collisions'])} pairs")

                # 9. Read-only Cypher fallback + write rejection
                r_cypher = parse_tool_json(
                    await session.call_tool(
                        "run_readonly_cypher",
                        {"cypher": "MATCH (d:Drug) WHERE d.status = $st RETURN d.name AS name ORDER BY name", "params": {"st": "approved"}, "limit": 5},
                    )
                )
                assert r_cypher["row_count"] == 5

                write_res = await session.call_tool(
                    "run_readonly_cypher",
                    {"cypher": "CREATE (x:Drug {norm_name: 'hack'}) RETURN x"},
                )
                assert write_res.is_error, "Write query should be rejected!"
                print("[PASS] run_readonly_cypher -> parameterized LIMIT works & mutations rejected")

                # 10. Dual-Store Patient Memory + Federation + Pareto Optimizer + Open-World Scorer
                r_pt = parse_tool_json(
                    await session.call_tool(
                        "create_or_load_patient_profile",
                        {"patient_id": "smoke_pt_1", "display_name": "Smoke Test Patient", "age": 74, "egfr": 44.0},
                    )
                )
                assert r_pt["created"] is True

                r_up = parse_tool_json(
                    await session.call_tool(
                        "upsert_patient_clinical_state",
                        {
                            "patient_id": "smoke_pt_1",
                            "add_drugs": HERO_REGIMEN,
                            "conditions": ["GI Bleeding", "Atrial Fibrillation"],
                            "prior_adverse_effects": [{"name": "Bleeding", "severity": "Severe"}],
                            "allergies": [{"name": "Dofetilide", "reaction": "QT prolongation"}],
                            "turn": 1,
                        },
                    )
                )
                assert len(r_up["patient"]["active_drugs"]) == 5

                # CQ1 federated with patient_id -> escalates bleeding conflicts & uses active meds automatically
                r_fed_cq1 = parse_tool_json(
                    await session.call_tool("check_direct_conflicts", {"patient_id": "smoke_pt_1"})
                )
                assert r_fed_cq1["conflict_count"] == 9
                assert r_fed_cq1["escalated_count"] >= 1, r_fed_cq1

                # CQ4 federated -> must exclude Dofetilide because patient is allergic to it!
                r_fed_cq4 = parse_tool_json(
                    await session.call_tool(
                        "find_conflict_free_alternatives",
                        {"target_drug": "Amiodarone", "patient_id": "smoke_pt_1"},
                    )
                )
                fed_subs = {s["substitute"] for s in r_fed_cq4["zero_conflict_substitutes"]}
                assert "Dofetilide" not in fed_subs, "Allergic drug should be excluded!"
                assert "Bretylium" in fed_subs

                # Full regimen optimizer federated with patient_id
                r_opt = parse_tool_json(
                    await session.call_tool("optimize_full_regimen", {"patient_id": "smoke_pt_1"})
                )
                assert len(r_opt["pareto_plans"]) >= 1
                assert r_opt["audit_trace"] is not None
                for plan in r_opt["pareto_plans"]:
                    chosen_names = {d["name"] for d in plan["new_regimen"]}
                    assert "Dofetilide" not in chosen_names

                # Patient subgraph export
                r_sub = parse_tool_json(
                    await session.call_tool("get_patient_context_subgraph", {"patient_id": "smoke_pt_1"})
                )
                assert r_sub["latest_audit"] is not None
                assert any(e["type"] == "ESCALATED_RISK" for e in r_sub["edges"])

                # Retire Amiodarone recently -> PAST_MED triggers washout conflict via MCP check_direct_conflicts
                stopped_3d = (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0).isoformat()
                r_retire = parse_tool_json(
                    await session.call_tool(
                        "upsert_patient_clinical_state",
                        {
                            "patient_id": "smoke_pt_1",
                            "remove_drugs": [
                                {"name": "Amiodarone", "outcome": "switched", "stop_reason": "Switching rhythm drug", "stopped_at": stopped_3d}
                            ],
                            "turn": 2,
                        },
                    )
                )
                assert "amiodarone" not in r_retire["patient"]["active_drug_norms"]
                assert "amiodarone" in r_retire["patient"]["washout_drug_norms"]
                r_wash_cq1 = parse_tool_json(
                    await session.call_tool("check_direct_conflicts", {"patient_id": "smoke_pt_1"})
                )
                assert any(c.get("washout_triggered") for c in r_wash_cq1["conflicts"]), r_wash_cq1

                # Expire Aspirin outside any washout -> Aspirin completed PAST_MED must NOT appear in check_direct_conflicts
                r_stop_asa = parse_tool_json(
                    await session.call_tool(
                        "upsert_patient_clinical_state",
                        {
                            "patient_id": "smoke_pt_1",
                            "remove_drugs": [{"name": "Aspirin", "stop_reason": "Completed course"}],
                            "turn": 3,
                        },
                    )
                )
                assert "acetylsalicylic acid" not in r_stop_asa["patient"]["active_drug_norms"]
                r_post_asa = parse_tool_json(
                    await session.call_tool("check_direct_conflicts", {"patient_id": "smoke_pt_1"})
                )
                assert all(
                    "acetylsalicylic acid" not in (c.get("norm_a"), c.get("norm_b"))
                    for c in r_post_asa["conflicts"]
                )

                # Open-World Mechanistic Scorer
                r_mech = parse_tool_json(
                    await session.call_tool(
                        "score_unrecorded_pair_mechanistically",
                        {"drug_a": "Metformin", "drug_b": "Lisinopril"},
                    )
                )
                assert r_mech["verdict"] in {
                    "CONFIRMED_DDI",
                    "UNRECORDED_HIGH_MECHANISTIC_RISK",
                    "UNRECORDED_MECHANISTICALLY_DISTINCT",
                }
                print(
                    f"[PASS] Dual-store MCP tools -> escalated={r_fed_cq1['escalated_count']}, "
                    f"allergy-safe Pareto plans={len(r_opt['pareto_plans'])}, "
                    f"mechanistic verdict={r_mech['verdict']}"
                )
    finally:
        shutil.rmtree(tmp_patients, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(run_tests())

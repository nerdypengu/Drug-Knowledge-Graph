"""End-to-end stdio smoke tests for scripts/mcp_server.py."""

from __future__ import annotations

import asyncio
import json
import sys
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
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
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


if __name__ == "__main__":
    asyncio.run(run_tests())

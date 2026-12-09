# Phase 3: Local-First Polypharmacy & Repurposing MCP Server

Implemented in `scripts/mcp_server.py` using `mcp==2.3.0` (`MCPServer`) and verified end-to-end over `stdio` via `scripts/test_mcp_server.py`.

## 1. Security & Relate Compliance
- **Strict Read-Only Engine:** Every call opens `data/polypharmacy.rl` via `relate.connect(str(db_path), read_only=True)` (`RELATE_DB_PATH` configurable).
- **Zero-Interpolation Cypher:** All inputs (drug lists, disease queries, thresholds, limits) are bound as `$param` parameters.
- **Bounded Queries:** Non-aggregate queries enforce `LIMIT` (capped at `100`).
- **Write Guard:** `run_readonly_cypher` rejects mutation keywords (`CREATE`, `MERGE`, `SET`, `DELETE`, `DETACH`, `REMOVE`, `DROP`, `ALTER`, `LOAD CSV`, `CALL {`) with `ToolError` in addition to the engine's `read_only=True` lock.
- **Tool Annotations:** All 9 tools advertise `readOnlyHint=True, idempotentHint=True`.

## 2. Exposed MCP Tools

| Tool | Competency Question | Purpose |
| :--- | :--- | :--- |
| `resolve_drugs` | — | Resolves clinical names & aliases (`Aspirin` → `Acetylsalicylic acid`) against `(:Drug)` and `(:DrugAlias)` |
| `check_direct_conflicts` | CQ1 | Pairwise `InteractionEvent` links, severities, mechanisms, adverse effects, and descriptions |
| `find_toxicity_convergence` | CQ2 | Finds `AdverseEffect` nodes triggered by `>= min_pairs` overlapping drug pairs + `Mechanism` paths |
| `detect_regimen_bottleneck` | CQ3 | Ranks regimen drugs by intra-regimen conflict degree and global degree |
| `find_conflict_free_alternatives` | CQ4 | 3-hop `TherapeuticCategory` substitute search with Closed-World guard (`status='approved'`, `degree >= 10`) + lowest-conflict fallback |
| `audit_dietary_conflicts` | CQ5 | Flags `FoodOrSupplement` conflicts across the regimen |
| `find_shared_target_repurposing` | CQ6–CQ8 | Cross-class shared targets (`target_drug`), guilt-by-target repurposing (`disease_query`), and regimen-safe filtering (`safe_for_regimen`) |
| `explain_enzyme_collisions` | CQ9 | Shared metabolic `Enzyme` (`BE*`) nodes across interacting pairs |
| `run_readonly_cypher` | Fallback | Parameterized read-only Cypher execution with automatic `LIMIT` enforcement |

## 3. Verification (`scripts/test_mcp_server.py`)
All end-to-end stdio assertions passed on 2026-12-07:
- `list_tools`: 9 tools registered
- `resolve_drugs`: 5 resolved (`Aspirin` → `Acetylsalicylic acid`), 1 unresolved (`FakeDrugXYZ`)
- CQ1: 9 direct pairs on hero regimen
- CQ2: Converged on `Bleeding / Anticoagulation` and `Drug Accumulation / Toxicity Risk`
- CQ3: `Amiodarone` identified as top bottleneck (`4` conflicts, `global_degree=839`)
- CQ4: `Bretylium`, `Dofetilide`, `Ibutilide` returned for `Amiodarone`; lowest-conflict fallback `Dexlansoprazole` returned for `Omeprazole`
- CQ5: 7 dietary/herbal flags (`Alcohol`, `Grapefruit`, `St. John's Wort`, `Vitamin K`)
- CQ6–CQ8: Cross-class targets, `Hypertension` repurposing, and regimen-safe repurposing (`Scopolamine` #1) verified
- CQ9: 3 shared-enzyme pairs across `Ketoconazole`, `Phenobarbital`, `Rifampicin`
- `run_readonly_cypher`: Parameterized read passed; `CREATE` mutation rejected (`is_error=True`)


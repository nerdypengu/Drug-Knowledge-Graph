# Dual-Store Sovereign Polypharmacy Context Graph — Implementation Plan

This implementation specification upgrades RelateDB (`d:\Tugas Kuliah\S2\Graf\RelateDB`) from a single-store pairwise DDI lookup prototype into a **Dual-Store Sovereign Polypharmacy Context Graph** targeting **NODES AI 2027** (themes: *Knowledge Graphs & GraphRAG* and *Graph Memory & Agents*).

> [!NOTE]
> **Codebase & Schema Alignment Notes (Verified against `relate-db==1.5.0` and `scripts/build_relate_db.py`)**
> - `polypharmacy.rl` keys `(:Drug)` on `norm_name` / `drugbank_id`, `(:Disease)` on `norm_name` (no `disease_id`), `(:AdverseEffect)` on `name` (no `effect_id`), and `(:TherapeuticCategory)` on `name` (ATC Level-4, linked via `BELONGS_TO`).
> - `relate-db==1.5.0` does not ship `execute_arrow()`, so all queries use standard `conn.execute(cypher, params).fetchall()` row dicts.
> - `polypharmacy.rl` has no direct `Disease -> AdverseEffect` edge (`Disease` links only to `Drug` via `INDICATED_FOR`), so condition-triggered escalations use an explicit Python clinical mapping table.
> - `scikit-learn` and `joblib` must be added to `requirements.txt` for Phase 2B (`mechanistic_scorer.py`); Phase 2A (`regimen_optimizer.py`) uses pure-Python exact branch-and-bound search so `scipy` is not required.

Before modifying any files, inspect `scripts/mcp_server.py`, `scripts/demo_app.py`, and `scripts/build_relate_db.py` to match the repository's existing Relate Python import, connection initialization, and stdio MCP server loop.

---

## 1. Architectural Mandate & Engine Constraints

The upgraded system separates static biomedical knowledge from mutable, per-patient clinical state across two isolated Relate store tiers:

1. **Immutable Biomedical Knowledge Base (`data/polypharmacy.rl`)**
   Remains strictly read-only (`read_only=True`) and under GitHub's 50 MB file threshold (currently 45.59 MB). It holds the deterministic 476-drug DrugBank/DDI/Food/Target/Enzyme/Disease graph and serves concurrent reads across all clinician sessions.
2. **Isolated Per-Patient Episodic Stores (`data/patients/{patient_id}.rl`)**
   Dynamically provisioned on disk when a clinician creates or selects a patient profile in the frontend. Each patient file stores longitudinal clinical facts (`ConditionRef`, `DrugRef`, `AdverseEffectRef`, `AllergyRef`) plus a compact latest `AuditTrace` summary node, enabling multi-turn clinical continuity without mutating or bloating the biomedical KB.

Three Relate engine rules govern all code in this plan:

- **No Cross-File Cypher Joins:** Relate does not join across separate `.rl` files inside one Cypher statement. Cross-store federation happens in Python inside `patient_graph_manager.py` / `mcp_server.py` by reading canonical key arrays (`active_drug_norms`, `condition_norms`, `prior_adverse_effect_names`, `allergy_drug_norms`) from `data/patients/{patient_id}.rl` and injecting them as bound parameters into `data/polypharmacy.rl` queries.
- **Single-Writer WAL Discipline:** Relate enforces single-writer locks per `.rl` file. Instead of maintaining a complex LRU open-connection pool for tiny (~10–30 node) patient graphs, each operation acquires a per-`patient_id` `threading.Lock`, opens a short-lived connection (`read_only=True` for reads, `read_only=False` for writes), executes parameterized queries, and closes cleanly via context manager so concurrent HTTP requests never collide or leak file handles.
- **Write-Time Grounding:** Never write unverified free-text strings into `data/patients/{patient_id}.rl`. Every state mutation must resolve drug names, conditions, and adverse effects against `data/polypharmacy.rl` first so only canonical identifiers (`norm_name`, `drugbank_id`, `AdverseEffect.name`, `Disease.norm_name`) are persisted.

---

## 2. Target Repository Structure

Preserve existing KGC scripts and `data/polypharmacy.rl` while adding the dual-store manager, algorithmic modules, frontend session explorer, and multi-turn evaluation harness:

```text
d:\Tugas Kuliah\S2\Graf\RelateDB\
├── data\
│   ├── polypharmacy.rl                 # Existing immutable biomedical KG (45.59 MB, read_only=True)
│   ├── patients\                       # Gitignored directory of per-patient .rl stores
│   │   └── {patient_id}.rl
│   ├── models\
│   │   └── mechanistic_risk.joblib     # Calibrated Open-World Mechanistic Risk Scorer artifact
│   └── benchmark\
│       ├── ddi_holdout.json            # Existing 30-pair holdout
│       └── multiturn_trajectories.json # Synthetic 4–6 turn clinical evaluation trajectories
├── scripts\
│   ├── mcp_server.py                   # Extended with patient_id federation + 5 new MCP tools
│   ├── demo_app.py                     # Extended with patient session API + interactive graph UI
│   ├── patient_graph_manager.py        # NEW: Per-patient WAL locks, grounding, federation, escalation
│   ├── regimen_optimizer.py            # NEW: Cypher neighborhood fetch + exact branch-and-bound Pareto solver
│   ├── mechanistic_scorer.py           # NEW: Non-DDI topological feature extractor + calibrated classifier
│   └── eval_multiturn.py               # NEW: Multi-turn longitudinal & ablation benchmark
├── requirements.txt                    # Updated with scikit-learn, joblib
└── AGENTS.md                           # Updated project rules & tool contracts for agentic runs
```

---

## 3. Phase 1: Per-Patient Episodic Graph (`scripts/patient_graph_manager.py`)

### Patient Store Schema (`data/patients/{patient_id}.rl`)

Initialize every new patient store with uniqueness constraints matching `polypharmacy.rl`'s canonical keys:

```cypher
// Core Patient State Nodes (keys aligned 1:1 with data/polypharmacy.rl)
(:Patient {patient_id: $pid, display_name: $name, age: $age, egfr: $egfr, created_at: $ts, updated_at: $ts})
(:ConditionRef {norm_name: $disease_norm, name: $name})
(:DrugRef {norm_name: $drug_norm, drugbank_id: $dbid, name: $name})
(:AdverseEffectRef {name: $effect_name})
(:AllergyRef {norm_name: $drug_norm, drugbank_id: $dbid, name: $name})

// Episodic Clinical Relationships
(:Patient)-[:HAS_CONDITION {status: "active", recorded_at: $ts}]->(:ConditionRef)
(:Patient)-[:ACTIVE_MED {dose: $dose, started_at: $ts, turn_added: $turn}]->(:DrugRef)
(:Patient)-[:PRIOR_ADE {severity: $sev, suspected_drug_norm: $drug_norm, turn_added: $turn}]->(:AdverseEffectRef)
(:Patient)-[:ALLERGIC_TO {reaction: $rxn, recorded_at: $ts}]->(:AllergyRef)

// Compact Latest Audit Snapshot (1 active snapshot per regimen hash; avoids unbounded candidate bloat)
(:AuditTrace {audit_id: $aid, timestamp: $ts, regimen_hash: $hash, summary: $summary})
(:Patient)-[:RECORDED_AUDIT]->(:AuditTrace)
```

*(Note: Full candidate swap lists and scores from `optimize_full_regimen` are returned directly as structured JSON to the API/UI rather than persisting dozens of transient candidate nodes on every exploratory run; `AuditTrace` records the latest concise audit/chosen plan summary.)*

### `PatientGraphManager` Implementation Requirements

1. **Connection Lifecycle:**
   - Maintain one thread-safe read helper targeting `data/polypharmacy.rl` (`read_only=True`).
   - Maintain a `dict[str, threading.Lock]` protected by a registry lock for per-`patient_id` serialization. Each patient read/write opens `data/patients/{patient_id}.rl`, runs its parameterized Cypher statements, and closes cleanly via `with relate.connect(...)`.
2. **Write-Time Grounding Gate (`ground_clinical_entities`):**
   - Given raw clinician inputs (`drugs`, `conditions`, `adverse_effects`), query `data/polypharmacy.rl`:
     - `drugs`: match `(:Drug)` / `(:DrugAlias)-[:ALIAS_OF]->(:Drug)` on `norm_name` (plus case-insensitive substring fallback if exact match misses) -> returns `norm_name`, `drugbank_id`, `name`.
     - `conditions`: match `(:Disease)` on `norm_name` (plus substring/alias normalization) -> returns `norm_name`, `name`.
     - `adverse_effects`: match `(:AdverseEffect)` on `name` (case-insensitive / substring) -> returns canonical `AdverseEffect.name`.
   - Return structured `grounded` vs. `unresolved` lists so the MCP server never writes ungrounded entity keys.
3. **Federated Context Snapshot (`get_federated_context(patient_id)`):**
   - Read `data/patients/{patient_id}.rl` and return a typed Python dataclass containing `active_drug_norms`, `condition_norms`, `prior_adverse_effect_names`, `allergy_drug_norms`, `age`, and `egfr`.
4. **Dynamic Severity Escalation Rule:**
   - Whenever `polypharmacy.rl` returns a `Moderate` (or `Unspecified`) `InteractionEvent` whose linked `AdverseEffect.name` matches any name in `prior_adverse_effect_names`—or matches a clinical risk mapped from `condition_norms` / `egfr` via an explicit Python `CONDITION_RISK_EFFECTS` table (e.g., renal impairment / `egfr < 60` paired with `Nephrotoxicity`, `Hyperkalemia`, `Drug Accumulation / Toxicity Risk`; GI ulcer/bleeding paired with `Bleeding / Anticoagulation`)—escalate `effective_severity` to `Contraindicated (Patient-Escalated)` and attach the exact patient node that triggered the escalation.

---

## 4. Phase 2: Core Algorithmic Extensions

### Module A: Exact Multi-Objective Regimen Optimizer (`scripts/regimen_optimizer.py`)

Replace single-drug greedy substitution with simultaneous multi-slot optimization across the patient's entire active regimen:

1. **Candidate Neighborhood Extraction:**
   Given $k$ active drugs (`regimen_norms`), run parameterized Cypher queries against `data/polypharmacy.rl` using `conn.execute(...).fetchall()` to fetch:
   - Every candidate drug $c$ (`status = 'approved'`, `degree >= 10`) sharing at least one `TherapeuticCategory` with slot $s \in \{1 \dots k\}$, excluding `allergy_drug_norms` and drugs previously flagged in `PRIOR_ADE.suspected_drug_norm` (always retaining the current slot drug $c_{\text{orig}}(s)$ as a baseline choice).
   - All pairwise `InteractionEvent` severity weights $w_{ij}$ (`Major = 10.0`, `Moderate = 3.0`, `Minor = 1.0`, `Unspecified = 2.0`, plus patient-escalated penalty `15.0`) among all candidate pairs $(i, j)$.
   - Shared `AdverseEffect` convergence links and shared `METABOLIZED_BY` `Enzyme` counts across candidate pairs.
2. **Exact Bounded Branch-and-Bound Solver (Pure Python):**
   - Because `polypharmacy.rl` contains 476 drugs across 259 ATC Level-4 `TherapeuticCategory` nodes, each regimen of $k \le 8$ drugs has a compact candidate matrix where exact branch-and-bound search with conflict lower-bound pruning finds the **globally optimal assignment** in milliseconds with **zero `scipy` dependency**.
   - Decision assignment $c_s \in C_s$ for each slot $s \in \{1 \dots k\}$ minimizes:
     $$\text{Score} = \sum_{s_1 < s_2} w(c_{s_1}, c_{s_2}) + \alpha \cdot \text{ConvergencePenalty} + \beta \cdot \text{SharedEnzymePenalty} + \lambda \sum_{s=1}^{k} \mathbb{I}[c_s \neq c_{\text{orig}}(s)]$$
   - Prune partial assignments whose accumulated conflict weight already exceeds the best complete solution found within the current swap budget.
3. **Pareto Frontier Output:**
   - Solve across three swap budgets (`max_swaps = 1`, `max_swaps = 2`, and `unconstrained`), returning up to three auditable remediation plans with exact risk reduction percentages, remaining conflicts, shared enzyme reductions, and a concise `AuditTrace` summary written to `data/patients/{patient_id}.rl`.

### Module B: Interpretable Open-World Mechanistic Risk Scorer (`scripts/mechanistic_scorer.py`)

Eliminate the false-safety assumption on drug pairs lacking an `InteractionEvent` edge in the 476-drug graph:

1. **Non-DDI Topological Feature Extraction:**
   For any unordered drug pair $(u, v)$, compute purely from non-DDI biological edges in `data/polypharmacy.rl`:
   - Count and Jaccard similarity of shared `METABOLIZED_BY` `Enzyme` nodes (pharmacokinetic collision proxy).
   - Count and Jaccard similarity of shared `TARGETS` `Target` nodes (pharmacodynamic overlap proxy).
   - Shared `TherapeuticCategory` (ATC Level-4) indicator and shared `INTERACTS_WITH_FOOD` conflict profile similarity.
2. **Calibrated Classifier Training (`train_mechanistic_scorer`):**
   - Build a training dataset from known `InteractionEvent` pairs in `polypharmacy.rl` paired with degree-matched negative drug pairs.
   - Fit a `CalibratedClassifierCV` wrapping a regularized `LogisticRegression` (or shallow `HistGradientBoostingClassifier`) using 5-fold stratified cross-validation, saving the fitted pipeline and validation metrics (`AUROC`, `AUPRC`, `Brier score`) to `data/models/mechanistic_risk.joblib`.
3. **Three-State Epistemic Verdict:**
   When auditing any pair $(u, v)$:
   - If an `InteractionEvent` exists in `polypharmacy.rl` -> return `CONFIRMED_DDI`.
   - If no edge exists and calibrated risk $p \ge \tau$ (default `0.50`) -> return `UNRECORDED_HIGH_MECHANISTIC_RISK` along with the top contributing biological path (e.g., *"No DDI edge in subgraph, but 0.72 mechanistic collision risk via shared CYP3A4 enzyme and 2 overlapping targets"*).
   - Otherwise -> return `UNRECORDED_MECHANISTICALLY_DISTINCT`.

---

## 5. Phase 3: MCP Server Extensions (`scripts/mcp_server.py`)

Extend existing tools (`check_direct_conflicts`, `find_toxicity_convergence`, `detect_regimen_bottleneck`, `find_conflict_free_alternatives`, `audit_dietary_conflicts`, `find_shared_target_repurposing`, `explain_enzyme_collisions`) with an optional `patient_id: str | None = None` parameter so every existing query automatically applies patient-specific escalations and allergy exclusions when a session is active, and register five new MCP tools:

| New MCP Tool Name | Store Target | Purpose & Inputs |
| :--- | :--- | :--- |
| `create_or_load_patient_profile` | `patients/{id}.rl` | Creates or opens a patient `.rl` graph (`patient_id`, `display_name`, `age`, optional `egfr`) and returns current longitudinal state. |
| `upsert_patient_clinical_state` | `polypharmacy.rl` -> `patients/{id}.rl` | Grounds free-text `add_drugs`, `remove_drugs`, `conditions`, `prior_adverse_effects`, and `allergies` against `polypharmacy.rl`, commits canonical nodes/edges to `patients/{id}.rl`, and returns grounding diagnostics. |
| `get_patient_context_subgraph` | `patients/{id}.rl` (+ `polypharmacy.rl` edges) | Exports the patient's clinical nodes, relationships, active DDI/escalation overlays, and latest `AuditTrace` summary as a clean JSON graph payload for frontend visualization. |
| `optimize_full_regimen` | Both (Federated) | Runs the Cypher + exact branch-and-bound Pareto optimizer across the patient's active regimen, updates the latest `AuditTrace` summary in `patients/{id}.rl`, and returns 1-swap / 2-swap / unconstrained plans. |
| `score_unrecorded_pair_mechanistically` | `polypharmacy.rl` | Evaluates pairs absent from `InteractionEvent` using `mechanistic_risk.joblib` and cites shared `Enzyme` / `Target` paths. |

---

## 6. Phase 4: Clinician Session Switcher & Patient Subgraph Explorer (`scripts/demo_app.py`)

Extend the zero-dependency Python `http.server` app (`scripts/demo_app.py`) with lightweight REST endpoints backed by `mcp_server.py` and a three-pane clinician interface:

### Backend HTTP Routes in `demo_app.py`
- `GET /api/patients` and `POST /api/patients`: List `data/patients/*.rl` profiles and create new patient graphs.
- `GET /api/patients/{patient_id}/graph`: Return the federated patient subgraph (`Patient`, `ConditionRef`, `DrugRef`, `AdverseEffectRef`, `AllergyRef`, active `InteractionEvent` / `ESCALATED_RISK` edges, and latest `AuditTrace`).
- `POST /api/patients/{patient_id}/state` and `POST /api/patients/{patient_id}/optimize`: Trigger grounded state updates and exact Pareto optimization (returning 1-swap / 2-swap / optimal candidate cards).
- `POST /api/chat`: Inject the active `patient_id` into the Gemini (`gemini-2.5-flash`) system context and MCP tool dispatch loop so conversational updates automatically persist to `data/patients/{patient_id}.rl`.

### Three-Pane Frontend Layout (Vanilla HTML/CSS/SVG, Zero NPM Build Step)
- **Left Pane (Patient Session & Profile Drawer):** Dropdown/card switcher for `data/patients/*.rl` graphs, quick form to create a new patient profile, and badges showing active medications, conditions, allergies, and prior adverse effects.
- **Center Pane (Interactive Patient Risk Subgraph Explorer):** Interactive SVG node-link graph rendering the active patient's `.rl` graph—color-coding `ACTIVE_MED` nodes, highlighting `ESCALATED_RISK` edges in crimson, and overlaying recommended Pareto candidate substitutes (emerald vs. rejected/conflicting in amber/red) so the doctor can click any node to inspect its mechanism, enzyme overlap, or swap rationale.
- **Right Pane (Multi-Turn Clinical Audit & Chat Panel):** Displays structured tool-call traces (`PatientGraphManager` grounding commits, Pareto swap cards, and Open-World mechanistic warnings) alongside natural-language explanations.

---

## 7. Phase 5: Multi-Turn Longitudinal & Ablation Benchmark (`scripts/eval_multiturn.py`)

Implement a reproducible benchmark script requiring zero external patient datasets:

1. **Synthetic Multi-Turn Trajectories (`data/benchmark/multiturn_trajectories.json`):**
   Generate **12–15 curated 4-to-6-turn clinician scenarios** (e.g., Turn 1 establishes CKD or prior GI bleeding; Turn 2 adds baseline anticoagulants/antihypertensives; Turn 3 introduces acute pain or infection; Turn 4 requests a safe therapeutic addition or full regimen optimization) with deterministic ground-truth outcomes derived from the full 191,135-pair raw DDI dataset (`data/processed/interactions.jsonl`).
2. **Core Architecture Comparison (`gemini-2.5-flash`):**
   - **A1 — Stateless Zero-Tool LLM:** Raw prompt history only.
   - **A3 — Unconstrained Text-to-Cypher:** Open `run_readonly_cypher` access without structured patient memory or Pareto optimization.
   - **A4 — Dual-Store Federated RelateDB + Optimizer + Mechanistic Scorer:** Full proposed architecture.
   - *(Optional Phase 5b extensions once A4 is verified: **A2 — Flat Vector-Only RAG** over chunked DrugBank/DDI text, and a local 7B–8B Ollama model tier.)*
3. **Output Metrics (`data/benchmark/results_summary.json` & Markdown table):**
   Measure Multi-Turn Contraindication Prevention Rate, Multi-Hop Toxicity Convergence F1, False-Safety Rate on Major DDIs, Pareto-Valid Substitution Rate, Open-World Mechanistic AUROC / Brier Score, and Mean Context Tokens & p95 Latency per Audit.

---

## 8. Execution Order

Execute the implementation strictly in this sequence, verifying each stage before advancing:

1. **Inspect Existing Code:** Review `scripts/mcp_server.py`, `scripts/demo_app.py`, and `scripts/build_relate_db.py` to confirm exact `relate` 1.5.0 Python API calls and existing tool schemas.
2. **Phase 1 (`scripts/patient_graph_manager.py`):** Implement per-patient WAL lock safety, Write-Time Grounding against `polypharmacy.rl`, federated context snapshots, and `Moderate -> Contraindicated` patient escalation with unit tests.
3. **Phase 2 (`scripts/mechanistic_scorer.py` & `scripts/regimen_optimizer.py`):** Add `scikit-learn` and `joblib` to `requirements.txt`, train and verify calibrated 5-fold CV metrics for `mechanistic_risk.joblib`, and verify exact branch-and-bound Pareto swap solutions on 5-to-8-drug test regimens.
4. **Phase 3 (`scripts/mcp_server.py`):** Wire `patient_id` federation into CQ1–CQ9 and register the 5 new MCP tools with smoke tests in `scripts/test_mcp_server.py`.
5. **Phase 4 (`scripts/demo_app.py`):** Add the patient session switcher, interactive SVG patient risk subgraph explorer, and context-aware chat routing.
6. **Phase 5 (`scripts/eval_multiturn.py`):** Build and run the multi-turn benchmark (A1, A3, A4) to generate empirical tables for the NODES AI 2027 presentation and graduate thesis report (expanding to A2/Ollama in Phase 5b if desired).

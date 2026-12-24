# RelateDB Clinical Polypharmacy Portal

Offline-first clinical decision-support and polypharmacy auditing workbench built on **Relate by Neo4j** (embedded `.rl` Cypher graph stores), **MCP (`stdio`)**, **FastAPI**, and **React + Vite**.

## Architecture: 3-Layer Federated Graph

1. **Layer 1 — Universal Biomedical KG (`data/polypharmacy.rl`, tracked in git):**
   DrugBank 5.1.10 drugs (`476`), DDI `InteractionEvent` nodes, mechanisms, adverse effects, metabolic enzymes, protein targets, disease indications, and food/supplement interactions, paired with Indonesian Apotek K24 `LocalProduct` nodes (`< 50 MB`).
2. **Layer 2 — Portable Patient Clinical Graph (`data/patients/{patient_id}.rl`, tracked starter profiles + gitignored runtime profiles):**
   Isolated per-patient `.rl` graph storing clinician ownership (`doctor_id`), diagnoses (`HAS_CONDITION`), renal `eGFR`, allergies (`ALLERGIC_TO`), past adverse effects (`PRIOR_ADE`), `AuditTrace`, and **typed temporal medication partitioning**:
   - **Active vs. Historical Separation:** Current regimens sit strictly on `(:Patient)-[:ACTIVE_MED]->(:DrugRef)` edges, while discontinued/completed courses move onto multi-episode `(:Patient)-[:PAST_MED {episode_id, started_at, stopped_at, outcome, stop_reason, washout_days}]->(:DrugRef)` edges so completed drugs never trigger false-positive live DDIs.
   - **Consequence Promotion:** Retiring an `ACTIVE_MED` with a `stop_reason` indicating intolerance/toxicity automatically promotes a permanent `[:PRIOR_ADE]->(:AdverseEffectRef)` edge, while hypersensitivity/allergy promotes `[:ALLERGIC_TO]->(:AllergyRef)` (blocking future re-prescription).
   - **Pharmacokinetic Washout Windows (`WASHOUT_WINDOW_DAYS`):** Long half-life / irreversible drugs (e.g., Amiodarone `42d`, Fluoxetine `35d`, Chloroquine/Hydroxychloroquine `30d`, Leflunomide `28d`, Phenobarbital `21d`, MAO inhibitors `14d`) remain federated into live DDI checks and fixed optimizer constraints only while `(now - stopped_at) < washout_days`, becoming purely archival once expired.
   Portable across countries and formularies.
3. **Layer 3 — Pluggable Country Formulary (`ID` vs `US` vs `GLOBAL`):**
   - **Indonesia (`ID`):** Apotek K24 commercial retail products linked inside `data/polypharmacy.rl` (IDR per-unit pricing, BPOM/KFA metadata).
   - **United States (`US`):** Isolated openFDA Drugs@FDA catalog in `data/formularies/us_fda.rl` (tracked in git; `375` matched DrugBank drugs across `14,610` active `CountryProduct` links).

---

## Quick Start (Run Immediately Using Precompiled `.rl` Databases)

The compiled graphs (`data/polypharmacy.rl`, `data/formularies/us_fda.rl`), trained ML scorer (`data/models/mechanistic_risk.joblib`), and compiled React bundle (`frontend/dist/`) are already tracked in git—so you do **not** need `Dataset/Raw/` or `data/processed/` just to run the app.

```powershell
# 1. Create and activate Python virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install Python backend dependencies
pip install -r requirements.txt

# 3. Configure environment variables (edit .env to set GEMINI_API_KEY and/or GATEWAY_*)
Copy-Item .env.example .env

# 4. Launch FastAPI + prebuilt React UI (pick either command)
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
# OR launcher script with auto-open browser on port 8765:
.\.venv\Scripts\python.exe scripts\demo_app.py --no-browser
```

Open `http://127.0.0.1:8000` (or `8765` for `demo_app.py`).

### Clinician Login Credentials (`backend/doctors.json`)
Demo accounts stored in [backend/doctors.json](backend/doctors.json) can be used directly or autofilled on the sign-in screen:

| Username | Password | Clinician | Default Country |
| :--- | :--- | :--- | :---: |
| `dr_sari` | `password123` | `dr. Sari Wijaya, Sp.PD` | `ID` |
| `dr_andi` | `password123` | `dr. Andi Pratama, Sp.JP` | `ID` |
| `dr_chen` | `password123` | `Dr. Marcus Chen, MD` | `US` |

### Frontend Development Mode (Optional — React + Vite Hot Reload)
Required only when modifying files under `frontend/src/`:

```powershell
Push-Location frontend
npm install
npm run dev      # Vite dev server on http://127.0.0.1:5173 (proxies /api -> 127.0.0.1:8000)
npm run build    # Compiles updated static assets into frontend/dist/ for FastAPI
Pop-Location
```

*(Keep `uvicorn backend.app:app --port 8000` running when using `npm run dev` on port `5173`.)*

---

## Understanding `data/processed/` and `data/patients/` (Gitignored Directories)

Both `data/processed/` and `data/patients/` are excluded in [.gitignore](.gitignore). Here is why they are not in git, when you need them, and how to recreate or populate them:

### 1. `data/processed/` — Intermediate Cleaned ETL Artifacts
- **Contents (~65 MB total):**
  - `aliases.json` — canonical DrugBank norm aliases
  - `drugs.json` — cleaned DrugBank drug metadata, categories, enzymes, targets, diseases
  - `food_interactions.json` — normalized drug-food/supplement conflict records
  - `interactions.jsonl` (~64 MB) — cleaned, severity-labeled & deduplicated pairwise DDI events
- **Do I need it to run the app?** **No.** The runtime FastAPI portal, MCP server, optimizer, and KG accuracy/GraphRAG report scripts read from `data/polypharmacy.rl` and `data/formularies/us_fda.rl`.
- **When you DO need it:** If you want to rebuild `data/polypharmacy.rl` from raw Kaggle CSVs (`scripts/build_relate_db.py`), run repurposing profiling (`scripts/profile_repurposing.py`), or run `scripts/eval_multiturn.py` (which reads `data/processed/interactions.jsonl`).
- **How to regenerate `data/processed/`:**
  1. Download the raw datasets below into `Dataset/Raw/`.
  2. Run:
     ```powershell
     .\.venv\Scripts\python.exe scripts\prepare_clean_data.py
     ```
  This creates `data/processed/` automatically and writes the held-out benchmark split (`data/benchmark/ddi_holdout.json`).

### 2. `data/patients/` — Runtime Layer-2 Portable Patient Graphs
- **Contents:** One isolated Relate database file per patient: `data/patients/{patient_id}.rl` (typically `~56–70 KB` each, plus a transient `.rl.wal` file during writes).
- **What is tracked vs. gitignored:** Two synthetic starter profiles (`demo_cardio_nsaid.rl` and `pt_indonesia_01.rl`) are tracked in git so a fresh clone immediately shows patients in the Dashboard. Any new patient files you create locally (`data/patients/*.rl`) and `.wal` lock files are automatically ignored by [.gitignore](.gitignore).
- **How new patients are added at runtime:**
  - Clicking **+ New Patient**, **Sample: Indonesia AFib**, or **Sample: ID to US Traveler** in the Dashboard
  - Calling `POST /api/patients` or MCP tool `create_or_load_patient_profile`
  - **Override storage path (tests / separate clinic profiles):** Set `RELATE_PATIENTS_DIR` in your environment or `.env` (used automatically by `PatientGraphManager`).
  - **Concurrency note:** `PatientGraphManager` guards each `patient_id` with a per-ID `threading.Lock` using short-lived read/write connections—run the FastAPI backend as a single worker process per `data/patients/` directory to avoid `.rl.wal` lock contention.

---

## Rebuilding Databases From Scratch (`Dataset/` -> `.rl`)

The scraped Indonesian pharmacy catalog (`Dataset/Raw/k24klik_products.jsonl` and `.csv`, `~2.7 MB`) is already included in git so collaborators never need to re-scrape Apotek K24. Large Kaggle CSVs and `Dataset/drug-drugsfda-0001-of-0001.json` (`120.1 MB`, above GitHub's `100 MB` file cap) stay gitignored—download them only if rebuilding from scratch:

### Dataset Sources
- **DrugBank 5.1.10 (`drugbank_clean.csv`)** — [Kaggle: devildev89/drug-bank-5110](https://www.kaggle.com/datasets/devildev89/drug-bank-5110)
- **Drug-Drug Interactions (`db_drug_interactions.csv`)** — [Kaggle: mghobashy/drug-drug-interactions](https://www.kaggle.com/datasets/mghobashy/drug-drug-interactions)
- **200-DDI Dataset (`DDI Database.json`)** — [Kaggle: shayanhusain/200-ddi-datasetseveritymechanisms-and-alternative](https://www.kaggle.com/datasets/shayanhusain/200-ddi-datasetseveritymechanisms-and-alternative)
- **Drug-Food Interactions (`Drug to Food interactions Dataset.json`)** — [Kaggle: shayanhusain/drug-food-interactions-dataset](https://www.kaggle.com/datasets/shayanhusain/drug-food-interactions-dataset)
- **Indonesian Pharmacy Catalog (`k24klik_products.jsonl` / `.csv`)** — Scraped locally via `scripts/scrape_k24klik.py` (`Dataset/Raw/k24klik_products.jsonl`)
- **US FDA Drugs@FDA (`Dataset/drug-drugsfda-0001-of-0001.json`)** — [openFDA Drugs@FDA Bulk Download](https://open.fda.gov/apis/drug/drugsfda/download/)

### Full Pipeline Commands (Windows PowerShell)

```powershell
# Phase 1: Profile raw CSV/JSON sources
.\.venv\Scripts\python.exe scripts\profile_data.py

# Phase 1.5: Clean, normalize, and generate data/processed/ + data/benchmark/ddi_holdout.json
.\.venv\Scripts\python.exe scripts\prepare_clean_data.py

# Phase 2: Compile core Layer-1 KG (data/polypharmacy.rl, < 50 MB)
.\.venv\Scripts\python.exe scripts\build_relate_db.py

# Layer 3 (Indonesia): Optionally re-scrape K24Klik & link LocalProduct nodes into polypharmacy.rl
# .\.venv\Scripts\python.exe scripts\scrape_k24klik.py
.\.venv\Scripts\python.exe scripts\ingest_k24_products.py

# Layer 3 (United States): Build isolated US openFDA formulary store (data/formularies/us_fda.rl)
.\.venv\Scripts\python.exe scripts\ingest_us_fda_products.py
```

---

## Testing & Evaluation Suites

```powershell
# Unit & MCP integration tests (uses temporary patient directories; covers grounding, escalation, PAST_MED separation, consequence promotion, and washout windows)
.\.venv\Scripts\python.exe scripts\test_patient_graph_manager.py
.\.venv\Scripts\python.exe scripts\test_mcp_server.py

# Benchmark 1: Deterministic KG link prediction, LOO repurposing ranking & K24 audit export -> results/
.\.venv\Scripts\python.exe scripts\eval_kg_accuracy.py

# Benchmark 2: 10-question S2 GraphRAG evaluation (Tanpa_RAG vs GraphRAG_1Hop vs GraphRAG)
.\.venv\Scripts\python.exe -u scripts\eval_graphrag_report.py --generator gateway --seed 42

# Benchmark 3: Cross-border portable patient graph validation (ID K24 <-> US openFDA)
.\.venv\Scripts\python.exe scripts\eval_country_portability.py
```

### MCP Client Config Example (`stdio`)

```json
{
  "mcpServers": {
    "polypharmacy-auditor": {
      "command": "<path-to-repo>\\.venv\\Scripts\\python.exe",
      "args": ["<path-to-repo>\\scripts\\mcp_server.py"],
      "env": {
        "RELATE_DB_PATH": "data/polypharmacy.rl",
        "RELATE_PATIENTS_DIR": "data/patients"
      }
    }
  }
}
```

---

## Project Layout

- `backend/` — FastAPI app (`app.py`), Pydantic request models (`schemas.py`), MCP stdio bridge (`mcp_bridge.py`), demo credentials (`doctors.json`)
- `frontend/` — React + Vite clinical portal (`src/components/`, compiled assets in `dist/`, including interactive `ACTIVE_MED` / `PAST_MED` / washout graph rendering)
- `pyproject.toml` — Package metadata and `[tool.pyright]` `extraPaths` configuration for `.venv` + `scripts/` import resolution
- `scripts/` — Ingestion, patient graph manager (`patient_graph_manager.py`), branch-and-bound swap optimizer (`regimen_optimizer.py`), country formulary manager (`formulary_manager.py`), MCP server (`mcp_server.py`), orchestrator (`clinical_orchestrator.py`), and evaluation scripts
- `data/` — Tracked `.rl` databases (`polypharmacy.rl`, `formularies/us_fda.rl`), starter patient graphs (`patients/demo_cardio_nsaid.rl`, `patients/pt_indonesia_01.rl`), trained scorer (`models/mechanistic_risk.joblib`), benchmark fixtures (`benchmark/`), plus gitignored local/ETL files (`patients/*.rl`, `processed/`)
- `results/` — Generated evaluation reports and CSV/JSON audit outputs
- `docs/` — Phase reports, ontology specs, evaluation plan (`docs/evaluation-plan.md`), and S2 report guides

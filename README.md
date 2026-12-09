# Offline Polypharmacy & Multi-Hop Drug Interaction Auditor

Local-first, zero-server polypharmacy auditing engine built on **Relate by Neo4j** (embedded `.rl` Cypher database) and exposed via **MCP**.

## Project Layout

- `agents.md` — Project goals, constraints, target ontology, and phased execution plan
- `scripts/` — All Python pipeline, profiling, ingestion, and evaluation scripts
  - `scripts/profile_data.py` — Phase 1 dataset profiling & template discovery
- `docs/` — Phase reports, raw dataset condition audits, competency questions, and ontology specs
- `Dataset/Raw/` — Source CSV/JSON datasets (expected input for Phase 1–2)
- `data/` — Target location for the compiled embedded database (`data/polypharmacy.rl`, Phase 2)

## Dataset Sources

Raw source files (placed in `Dataset/Raw/` for Phase 1–2 ETL; excluded from git):

- **DrugBank 5.1.10 (`drugbank_clean.csv`)** — [Kaggle: devildev89/drug-bank-5110](https://www.kaggle.com/datasets/devildev89/drug-bank-5110)
- **Drug-Drug Interactions (`db_drug_interactions.csv`)** — [Kaggle: mghobashy/drug-drug-interactions](https://www.kaggle.com/datasets/mghobashy/drug-drug-interactions)
- **200-DDI Dataset: Severity, Mechanisms & Alternatives (`DDI Database.json`)** — [Kaggle: shayanhusain/200-ddi-datasetseveritymechanisms-and-alternative](https://www.kaggle.com/datasets/shayanhusain/200-ddi-datasetseveritymechanisms-and-alternative)
- **Drug-Food Interactions Dataset (`Drug to Food interactions Dataset.json`)** — [Kaggle: shayanhusain/drug-food-interactions-dataset](https://www.kaggle.com/datasets/shayanhusain/drug-food-interactions-dataset)

## Setup (Windows PowerShell)

```powershell
# 1. Create and activate the virtual environment (if not already present)
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Copy environment template
Copy-Item .env.example .env
```

## Phase 1 & 2: Profiling, Cleaning, and Relate Compilation

```powershell
# Phase 1: Profile raw datasets
.\.venv\Scripts\python.exe scripts\profile_data.py

# Phase 1.5: Clean, normalize, and carve out held-out benchmark
.\.venv\Scripts\python.exe scripts\prepare_clean_data.py

# Phase 2: Compile data/polypharmacy.rl (< 50 MB) and verify read-only CQ1-CQ9
.\.venv\Scripts\python.exe scripts\build_relate_db.py

# Phase 3: Run MCP stdio server or end-to-end smoke tests
.\.venv\Scripts\python.exe scripts\mcp_server.py
.\.venv\Scripts\python.exe scripts\test_mcp_server.py

# Launch Visual Demo UI + AI Chat (wired to mcp_server.py over stdio)
# Optional: set GEMINI_API_KEY in .env to enable the Google AI Studio chat panel
.\.venv\Scripts\python.exe scripts\demo_app.py
```

### MCP Client Config Example (`stdio`)

```json
{
  "mcpServers": {
    "polypharmacy-auditor": {
      "command": "D:\\Tugas Kuliah\\S2\\Graf\\RelateDB\\.venv\\Scripts\\python.exe",
      "args": ["D:\\Tugas Kuliah\\S2\\Graf\\RelateDB\\scripts\\mcp_server.py"],
      "env": {
        "RELATE_DB_PATH": "data/polypharmacy.rl"
      }
    }
  }
}
```

See [docs/](docs/) for the Phase 1 profiling report, raw dataset conditions, Phase 1.5 cleaning summary, Phase 2 build verification, and Phase 3 MCP server documentation.


# Raw Dataset Conditions & ETL Guardrails

Phase 1 inspection revealed seven concrete data quality and schema conditions in `Dataset/Raw/` that Phase 2 ETL and Phase 3 MCP queries must handle explicitly.

## 1. Directory Location Mismatch
- `agents.md` expects raw files in `data/raw/`, while the downloaded dataset currently resides in `Dataset/Raw/`.
- **Action:** Scripts should default/configure via `RAW_DATA_DIR` (`.env.example`) and fall back cleanly between `data/raw` and `Dataset/Raw`.

## 2. `drugbank_clean.csv` Stub & Duplicate Rows
- Total CSV rows: **16,762**, but only **15,235** are full drug records (rows with non-empty `type`).
- The remaining **1,527** rows are XML-flattening artifacts:
  - **596** rows have empty `drugbank-id` and `name` (some contain orphaned `targets` / `pathways` values).
  - **931** rows have `drugbank-id` and `name` populated, but `type`, `groups`, `atc-codes`, and `description` are completely empty.
- **248** of the 1,701 DDI drugs appear twice in `drugbank_clean.csv` — including key benchmark drugs such as **Acetylsalicylic acid** (`DB00945`, line 503 empty stub vs. line 1844 full record), **Simvastatin** (`DB00641`, line 658 empty stub vs. line 1421 full record), **Omeprazole** (`DB00338`, line 938 full vs. line 939 stub), and **Warfarin** (`DB00682`, line 1480 full vs. line 1952 stub).
- **ETL Guardrail:** Filter `drugbank_clean.csv` to rows with non-empty `type` (or merge non-empty fields per `drugbank-id`). A naive "first row wins" dictionary lookup will drop `status` and `atc-codes` for Acetylsalicylic acid and Simvastatin.

## 3. Excluded `categories` Column & `atc-codes` Format
- Per `Dataset/Raw/Readme.md`, DrugBank's `categories` field was **excluded** from `drugbank_clean.csv`.
- `atc-codes` is present (3,403 non-empty rows overall; **1,566 / 1,701 = 92.06%** of DDI drugs), but stored as a **space-concatenated string** mixing uppercase ATC levels 1–3 and mixed-case level 4 pharmacological subgroups, e.g.:
  - `Warfarin`: `'Vitamin K antagonists BLOOD AND BLOOD FORMING ORGANS ANTITHROMBOTIC AGENTS'`
  - `Amiodarone`: `'Antiarrhythmics, class III CARDIOVASCULAR SYSTEM ANTIARRHYTHMICS, CLASS I AND III CARDIAC THERAPY'`
  - `Simvastatin`: includes `'HMG CoA reductase inhibitors'` alongside combination-product ATC tags (`'DRUGS USED IN DIABETES Dipeptidyl peptidase 4 (DPP-4) inhibitors ... Combinations of various lipid modifying agents'`).
- **ETL Guardrail:** `TherapeuticCategory` nodes must be derived from `atc-codes` using structured parsing (prioritizing specific non-combination pharmacological subgroups rather than naive whitespace splitting).

## 4. Drug Naming & Synonym Canonicalization (`Aspirin` vs. `Acetylsalicylic acid`)
- Both `db_drug_interactions.csv` and `drugbank_clean.csv` use DrugBank canonical names.
- Notably, **`Aspirin`** has **0 matches** in both `db_drug_interactions.csv` and `drugbank_clean.csv`, whereas **`Acetylsalicylic acid`** has **425** DDI rows (`DB00945`).
- Conversely, `DDI Database.json` uses common clinical names (e.g., `Warfarin` + `Ibuprofen`, `Safer_alternative: "Acetaminophen (Paracetamol)"`).
- **ETL & Query Guardrail:** Include a deterministic alias/synonym normalizer (e.g., `aspirin -> acetylsalicylic acid`, `paracetamol -> acetaminophen`) at query/MCP resolution time and during `DDI Database.json` enrichment.

## 5. Bidirectional Duplicates & Generic DDI Template #1
- `db_drug_interactions.csv` has **191,541** rows representing **191,135** unique unordered drug pairs (**406** duplicate or reversed pairs).
- **Template #1** (`The risk or severity of adverse effects can be increased when <DRUG_1> is combined with <DRUG_2>.`) accounts for **60,722 rows (31.70%)** and states only a generic risk increase without naming a specific `AdverseEffect` or `Mechanism`.
- Meanwhile, templates #2–#15 (and the remaining 71 templates) encode explicit pharmacodynamic/pharmacokinetic mechanisms (decreased/increased metabolism, increased/decreased serum concentration, excretion reduction) and specific adverse effects (hypotension, QTc prolongation, CNS depression, anticoagulation/bleeding, hypoglycemia, bradycardia, hypokalemia).
- **ETL Guardrail:** Deduplicate unordered pairs (or store distinct directional descriptions if asymmetric) and distinguish generic risk flags from specific `AdverseEffect` nodes so CQ2 ("Cumulative Toxicity Convergence") does not falsely converge on a generic `"Unspecified Adverse Effect"` bucket.

## 6. `DDI Database.json` Record Count & Coverage
- Despite the dataset folder/reference name `200-ddi-dataset...`, `DDI Database.json` contains **180 records** (`major=63`, `moderate=52`, `minor=65`), representing **172** unique unordered drug pairs and **210** unique drug names.
- **114 / 172** unordered pairs match `db_drug_interactions.csv` by exact normalized name; unmatched pairs largely involve combination formulations, generic/brand variants, or drugs outside the 1,701-drug DDI CSV.
- **Benchmark Guardrail:** Hold out a clean stratified subset of the 114 matched pairs (plus canonicalized alias matches) for Phase 4 evaluation, rather than assuming all 180 records exist verbatim in `db_drug_interactions.csv`.

## 7. `Drug to Food interactions Dataset.json` Mixes Conflicts with Dosing Instructions
- Contains **1,423** drugs and **2,512** free-text interaction bullets (**978 / 1,423** overlap with the 1,701 DDI drugs).
- Bullets include both **true dietary/herbal conflicts** (e.g., `"Avoid grapefruit products..."`, `"Avoid St. John's Wort..."`, `"Avoid alcohol..."`, `"Avoid foods rich in vitamin K..."`, `"Avoid herbs and supplements... garlic, ginger, bilberry..."`) and **routine dosing/administration notes** (e.g., Omeprazole: `"Take before a meal."`; Acetylsalicylic acid: `"Take with a full glass of water."`; Amiodarone: `"Take with or without food."`).
- **ETL Guardrail:** Filter/classify bullets via deterministic regex extraction into concrete `FoodOrSupplement` entities (`Grapefruit`, `Alcohol`, `St. John's Wort`, `Vitamin K`, `Garlic`, `Ginger`, `Ginkgo biloba`, etc.) instead of ingesting benign `"Take with water"` sentences as food conflicts.


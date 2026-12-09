# Phase 1.5: Cleaning, Normalization & KGC Verification Results

Executed via `scripts/kgc_rules.py` and `scripts/prepare_clean_data.py` on 2026-12-06.

## 1. Fixes Applied to Raw Dataset Conditions

| Finding | Resolution Implemented | Verified Outcome |
| :--- | :--- | :--- |
| DrugBank stub/duplicate rows | Filtered `drugbank_clean.csv` to rows with non-empty `type` (`15,235` full records) and merged duplicate full records | **1,701 / 1,701** DDI drugs enriched (**0 missing DrugBank**, **1,579 approved**) |
| Excluded `categories` / noisy `atc-codes` | Deterministic ATC Level-4 parser (`parse_atc_level4`) preserving acronyms (`HMG`, `DPP-4`, `III`, `ACE`) and dropping combination-product noise | **1,551 / 1,701** DDI drugs mapped to clean `TherapeuticCategory` classes |
| Synonym gaps (`Aspirin`, `Rifampin`, etc.) | Canonical alias map (`CANONICAL_DRUG_ALIASES`) applied to DDI, Drug-Food, and `DDI Database.json` | `DDI Database.json` matched pairs rose to **129 / 180** records (**125** unique pairs) |
| All 86 DDI templates + Template #1 generic noise | Deterministic regex KGC (`extract_ddi_kgc`) covering **100%** of rows, separating generic Template #1 (`60,660` pairs) from specific `AdverseEffect` nodes | **191,541 / 191,541** rows matched into **191,135** unordered pairs, **18** `Mechanism` types, **62** `AdverseEffect` nodes |
| Held-out evaluation split | Stratified holdout (seed=42, 10 per severity level) saved before enrichment | **30** pairs held out in `data/benchmark/ddi_holdout.json`; **95** pairs enriched |
| Food vs. dosing instructions | `extract_food_conflicts` ignores routine `Take ...` / `Drink plenty of fluids` / `No food interactions` bullets | **1,059** actionable conflict edges across **45** `FoodOrSupplement` entities |

## 2. Generated Local Artifacts
- `data/processed/drugs.json` — 1,701 enriched `Drug` records (gitignored intermediate)
- `data/processed/interactions.jsonl` — 191,135 deduplicated `InteractionEvent` records with `mechanisms`, `adverse_effects`, `is_generic_only`, and `severity` (gitignored intermediate)
- `data/processed/food_interactions.json` — 1,059 actionable `Drug -> FoodOrSupplement` conflict records (gitignored intermediate)
- `data/processed/aliases.json` — Canonical clinical alias map (gitignored intermediate)
- `data/benchmark/ddi_holdout.json` — 30 stratified held-out pairs (`Major`: 10, `Moderate`: 10, `Minor`: 10) for leak-free Phase 4 evaluation

## 3. Hero Regimen End-to-End Sanity Check
Input: `['Warfarin', 'Aspirin', 'Amiodarone', 'Simvastatin', 'Omeprazole']` (`Aspirin` → `acetylsalicylic acid`):
- **CQ2 (Cumulative Toxicity Convergence):**
  - `Drug Accumulation / Toxicity Risk` (**6 pairs** via `Increased Serum Concentration` / `Decreased Metabolism`)
  - `Bleeding / Anticoagulation` (**3 pairs**: `warfarin + acetylsalicylic acid`, `warfarin + amiodarone`, `warfarin + simvastatin`)
- **CQ3 (Bottleneck Ranking):** `warfarin` (`4/4`, deg `520`), `amiodarone` (`4/4`, deg `839`), `omeprazole` (`4/4`, deg `393`), `acetylsalicylic acid` (`3/4`, deg `425`), `simvastatin` (`3/4`, deg `407`).
- **CQ5 (Food/Supplement Flags):** `warfarin` (`Vitamin K`, `Grapefruit`, `St. John's Wort`, `Garlic`, `Ginger`, `Ginkgo biloba`, `Bilberry`, `Danshen`, `Piracetam`), `acetylsalicylic acid` (`Alcohol`, anticoagulant herbs), `amiodarone` (`Grapefruit`, `St. John's Wort`), `simvastatin` (`Grapefruit`).


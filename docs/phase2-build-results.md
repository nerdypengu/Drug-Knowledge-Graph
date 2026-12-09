# Phase 2: Relate Knowledge Graph Build & Verification

Built via `scripts/build_relate_db.py` into `data/polypharmacy.rl` on 2026-12-07 (including Path B biological target, enzyme, and disease repurposing extension).

## 1. Build Configuration & File Size
- **Target File:** `data/polypharmacy.rl`
- **File Size:** **47,800,320 bytes (45.59 MB)** (under the 50 MB GitHub threshold)
- **Build Time:** **20.28 s**
- **Subgraph Selection:** Induced high-signal cohort (`min_degree=350` approved drugs with ATC Level-4 classes, plus all `DDI Database.json` matched drugs and hero/CQ4 peer drugs) preserving **100% of interaction edges** among the selected `476` drugs so CQ4/CQ8 Closed-World negation has zero dropped intra-cohort edges.

## 2. Imported Graph Counts (Verified via `read_only=True`)

### Nodes
| Label | Count |
| :--- | ---: |
| `Drug` | 476 |
| `DrugAlias` | 13 |
| `InteractionEvent` | 59,515 |
| `AdverseEffect` | 50 |
| `Mechanism` | 17 |
| `TherapeuticCategory` | 259 |
| `FoodOrSupplement` | 37 |
| `Target` | 420 |
| `Enzyme` | 88 |
| `Disease` | 70 |

### Relationships
| Type | Count |
| :--- | ---: |
| `PARTICIPATES_IN` | 119,030 |
| `HAS_MECHANISM` | 59,766 |
| `CAUSES_EFFECT` | 42,983 |
| `TARGETS` | 1,449 |
| `METABOLIZED_BY` | 1,068 |
| `INDICATED_FOR` | 903 |
| `BELONGS_TO` | 635 |
| `INTERACTS_WITH_FOOD` | 564 |
| `ALIAS_OF` | 13 |

## 3. Parameterized Read-Only Verification (CQ1–CQ9)

### Pharmacovigilance Audit (`Warfarin`, `Aspirin`, `Amiodarone`, `Simvastatin`, `Omeprazole`)
- **CQ1 (Direct Conflict Audit):** **9** interacting pairs returned, including `[Major]` tags on `Amiodarone + Simvastatin` (`Decreased Metabolism`) and `Amiodarone + Warfarin` (`Pharmacodynamic Synergism`).
- **CQ2 (Cumulative Toxicity Convergence):** **2** converging adverse effects:
  - `Drug Accumulation / Toxicity Risk` (**6 pairs** via `Decreased Metabolism`, `Increased Serum Concentration`)
  - `Bleeding / Anticoagulation` (**3 pairs** via `Pharmacodynamic Synergism`)
- **CQ3 (Regimen Bottleneck Detection):** `Amiodarone` ranked #1 (`4` regimen conflicts, `global_degree=839`), ahead of `Warfarin` (`4`, `520`) and `Omeprazole` (`4`, `393`).
- **CQ4 (Conflict-Free Same-Class Substitute for Amiodarone, `status='approved'`, `degree >= 10`):** **3** zero-conflict substitutes in `Antiarrhythmics, class III`: `Dofetilide` (`267`), `Bretylium` (`242`), `Ibutilide` (`159`).
- **CQ5 (Cross-Domain Lifestyle Audit):** **7** dietary/herbal conflict flags across `Acetylsalicylic acid + Alcohol`, `Amiodarone + Grapefruit / St. John's Wort`, `Simvastatin + Grapefruit`, and `Warfarin + Grapefruit / St. John's Wort / Vitamin K`.

### Biological Target & Repurposing Queries
- **CQ6 (Cross-Class Shared-Target Pairs):** Top 5 include `Aripiprazole <-> Clozapine` (25 shared targets), `Aripiprazole <-> Ziprasidone` (25), `Clozapine <-> Ziprasidone` (23), `Aripiprazole <-> Asenapine` (20), and `Amoxapine <-> Aripiprazole` (19).
- **CQ7 (Guilt-by-Target Repurposing for `Hypertension`):** Top 5 candidates: `Aripiprazole` (14 targets), `Dronedarone` (13 targets via `Nilvadipine`, `Nicardipine`, `Methyldopa`, `Doxazosin`), `Clozapine` (11), `Methotrimeprazine` (11), `Ziprasidone` (10).
- **CQ8 (Hero-Regimen-Safe Repurposing for `Hypertension`):** Filtering CQ7 against the hero regimen removes interacting candidates (`Aripiprazole`, `Dronedarone`, `Clozapine`, etc.) and returns regimen-safe candidates: `Scopolamine` (7 targets), `Glycopyrronium` (5), `Procyclidine` (4), `Trifluoperazine` (3), `Phenylephrine` (3).
- **CQ9 (Shared-Enzyme PK Collisions):** Top 5 DDI pairs by shared metabolic enzymes: `Dronabinol + Ketoconazole` (11 enzymes), `Ketoconazole + Phenobarbital` (11), `Phenobarbital + Rifampicin` (11), `Dronabinol + Phenobarbital` (10), `Dronabinol + Rifampicin` (10).

# Phase 2 Ontology & KGC Design Plan (Post-Phase 1)

This refines the target ontology in `agents.md` and competency questions in `docs/Question.md` based on Phase 1 empirical profiling.

## 1. Revised Scope & Size Budget (< 50 MB `.rl` Target)
- Filtering `db_drug_interactions.csv` to pairs where both drugs are `approved` in `drugbank_clean.csv` retains **1,579 drugs** and **171,908 DDI rows (89.75%)** — or all **1,701 drugs** / **191,135 unordered pairs** if keeping non-approved DrugBank drugs for completeness (keeping `status` property on `(:Drug)` allows filtering at query time while keeping the graph compact).
- Deduplicating unordered pairs + extracting deterministic `Mechanism` and `AdverseEffect` nodes keeps the vocabulary tight (~86 templates -> ~15–30 canonical `Mechanism` and `AdverseEffect` nodes) so `data/polypharmacy.rl` stays well under the 50 MB GitHub limit.

## 2. Node & Relationship Adjustments
| Node / Rel | Source & Phase 1 Adjustment |
| :--- | :--- |
| `(:Drug {name, norm_name, drugbank_id, status, degree})` | From deduplicated `drugbank_clean.csv` rows with `type != ''`. Store `status = 'approved'` if `'approved'` in `groups`. Precompute or query total DDI degree for CQ4 Closed-World guard. |
| `(:DrugAlias {name, norm_name})-[:ALIAS_OF]->(:Drug)` *(or lookup map)* | Maps common names like `aspirin -> acetylsalicylic acid` so clinical queries resolve cleanly. |
| `(:InteractionEvent {pair_key, description, severity, template_id})` | Deduplicated from `db_drug_interactions.csv`, enriched with `severity` (`Major`/`Moderate`/`Minor`, or `Unspecified`) from `DDI Database.json`. |
| `(:AdverseEffect {name})` | Extracted via regex from `Interaction Description` (e.g., `Hypotension`, `QTc Prolongation`, `CNS Depression`, `Bleeding / Anticoagulation`, `Hypoglycemia`, `Bradycardia`, `Hypokalemia`, etc.). Template #1 (`risk or severity of adverse effects`) maps to `InteractionEvent` without creating a false specific convergence node (or tagged `General Adverse Effect` excluded from CQ2 convergence). |
| `(:Mechanism {type})` | Extracted via regex (e.g., `Decreased Metabolism`, `Increased Serum Concentration`, `Decreased Serum Concentration`, `Increased Metabolism`, `Decreased Excretion Rate`, `Decreased Therapeutic Efficacy`, `Pharmacodynamic Synergism / Antagonism`). |
| `(:TherapeuticCategory {name, level})` | Parsed from `drugbank_clean.csv` `atc-codes` (since `categories` column is excluded). Strip combination-drug noise (`in combination`, `Combinations ...`) and extract Level 4 subgroups (e.g., `HMG CoA reductase inhibitors`, `Proton pump inhibitors`) for CQ4 same-class substitution. |
| `(:FoodOrSupplement {name})` | Extracted via regex from `Drug to Food interactions Dataset.json`, ignoring benign administration bullets (`Take with water`, `Take with or without food`). |

## 3. Competency Question Alignment (`docs/Question.md`)
- **CQ1 (Direct Conflict Audit, 1-hop/2-hop via `InteractionEvent`):** Returns pairwise `InteractionEvent` descriptions and `Mechanism` paths for any drug list.
- **CQ2 (Cumulative Toxicity Convergence):** Finds `AdverseEffect` nodes reached by `>= 2` distinct drug pairs in the regimen, returning contributing pairs and `Mechanism` paths.
- **CQ3 (Regimen Bottleneck Detection):** Counts distinct conflict edges per drug in the regimen to identify the highest-degree bottleneck drug.
- **CQ4 (Conflict-Free Alternative Discovery + Closed-World Guard):** Traverses `(:Drug)-[:BELONGS_TO]->(:TherapeuticCategory)<-[:BELONGS_TO]-(candidate:Drug)` where `candidate.status = 'approved'`, `candidate` has `>= 10` total interaction edges in the graph (preventing isolated-stub false negatives), and `candidate` has `0` `InteractionEvent` paths to the remaining drugs in the regimen.
- **CQ5 (Cross-Domain Lifestyle Audit):** Checks `(:Drug)-[:INTERACTS_WITH_FOOD]->(:FoodOrSupplement)` for the regimen (filtered to specific substances or user-provided dietary items).


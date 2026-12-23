# RelateDB Evaluation & Metrics Plan (Graph Accuracy + S2 GraphRAG)

This document defines the complete evaluation plan for **RelateDB** (`d:\Tugas Kuliah\S2\Graf\RelateDB`), combining:
1. **Graph Output Accuracy & Ranking Verification** (inspired by [evaluation_metrics_guide_example.md](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/docs/evaluation_metrics_guide_example.md)) — verifying that graph retrieval, open-world mechanistic link prediction, drug substitution/repurposing, and Indonesian Apotek K24 entity matching produce accurate, non-hallucinated outputs.
2. **S2 GraphRAG Report Compliance** ([format_laporan.md](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/docs/format_laporan.md)) — running the mandatory 10-question stratified validation (`Tanpa RAG` vs. `GraphRAG` at `temperature=0`, blinded cross-family `LLM-as-judge`, token accounting, and `results/per_question.csv`).
3. **Multi-Turn Longitudinal Agent Safety** ([eval_multiturn.py](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/scripts/eval_multiturn.py)) — verifying stateful patient escalation and allergy-safe Pareto regimen optimization across 4-turn doctor–system trajectories.

---

## 1. How the Evaluations Work ("Hidden-Answer & Ground-Truth Exams")

Every benchmark in RelateDB works like a blind exam: we either **hide known edges** from `data/polypharmacy.rl`, **compare against deterministic DrugBank/K24 ground truth**, or **freeze a patient's state turn-by-turn** and grade how accurately the graph and LLM recover the truth.

### A. Graph Accuracy & Hidden-Edge Exams (`scripts/eval_kg_accuracy.py` — Planned)

#### 1. Open-World DDI Link & Holdout Exam
**Exam question:** *"Hide the `InteractionEvent` edge between two drugs (or test on held-out pairs in `data/benchmark/ddi_holdout.json`). Looking only at non-DDI biology (`METABOLIZED_BY` enzymes, `TARGETS` proteins, `BELONGS_TO` ATC classes, `INDICATED_FOR` diseases, and `INTERACTS_WITH_FOOD`), can the model still score true interacting pairs higher than degree-matched safe pairs?"*

1. **Train / Holdout Split:**
   - **5-Fold Degree-Stratified CV** (`seed=42`) in [scripts/mechanistic_scorer.py](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/scripts/mechanistic_scorer.py): `20,000` positive DDI pairs vs. `20,000` degree-matched negative pairs (`AUROC = 0.6707`, `AUPRC = 0.6968`, `Brier = 0.2245`).
   - **Unseen Pair Holdout Check:** Score all pairs in [data/benchmark/ddi_holdout.json](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/data/benchmark/ddi_holdout.json) + `1,000` sampled non-DDI pairs to check `Precision@K` and `Recall@K` for unrecorded high-risk warnings (`UNRECORDED_HIGH_MECHANISTIC_RISK`).
2. **Why this matters:** Prevents **false-safety** when a DDI edge is missing from the 476-drug subgraph.

#### 2. Indication / Repurposing & Same-Class Substitute Ranking (CQ4 / CQ7 / CQ8)
**Exam question:** *"Mask one known `(Drug)-[:INDICATED_FOR]->(Disease)` link for a target disease (e.g., `Hypertension`, `Heart Failure`, `Atrial Fibrillation`). Using shared `TARGETS` protein bridges (`CQ7`), can the graph rank the masked true drug near `#1` out of all candidate drugs?"*

1. **Leave-One-Out Edge Masking:** Temporarily exclude the held-out `INDICATED_FOR` edge in the query (`WHERE cand <> $held_out` or temporary copy), rank all candidate approved drugs by `shared_targets` + `degree`, and record where the masked drug lands.
2. **Grade:** Report `Hit@1`, `Hit@3`, `Hit@5`, `MRR`, and `MAP` across diseases with `>= 5` approved drugs.

#### 3. Indonesian Apotek K24 Entity-Linking Audit ([ingest_k24_products.py](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/scripts/ingest_k24_products.py))
**Exam question:** *"When we link scraped Indonesian `LocalProduct` items from `k24klik.com` (`Komposisi` + `product_name`) to canonical `Drug` nodes via `CONTAINS_ACTIVE_INGREDIENT`, how accurate are the matches?"*

1. **Stratified Audit Sample:** Draw a deterministic sample (`seed=42`, e.g., `60` matched products + `20` unmatched products) from [Dataset/Raw/k24klik_products.jsonl](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/Dataset/Raw/k24klik_products.jsonl) (currently `963` scraped, `788` linked across `90` drugs).
2. **Manual Verification Key:** Grade each sampled link (`Correct`, `Wrong Ingredient`, `Missed Multi-Ingredient`) to report **Ingredient-Linking Precision**, **Recall**, and **False-Link Rate** (crucial so doctors never get a wrong Indonesian brand suggested).

---

### B. S2 GraphRAG 10-Question Validation (`scripts/eval_graphrag_report.py` — Planned)

Directly fulfills **Section D of [format_laporan.md](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/docs/format_laporan.md)** from a **clinician's perspective** (including Indonesian K24 availability constraints).

1. **Same Generator LLM & Decoding:**
   - Run both **`Tanpa RAG` (LLM only)** and **`GraphRAG` (RelateDB subgraph retrieval + serialized Cypher context)** using the **same generator model** (e.g., `qwen3.5:9b` via local gateway or `gemini-2.5-flash`) at **`temperature = 0`**, with **identical system prompts and output format rules** so token differences come strictly from retrieved graph context.
   - **Ablation Study:** Compare `1-hop` vs. `2–3 hop` subgraph retrieval (or `GraphRAG Raw` vs. `GraphRAG + ClinicalOrchestrator`).

2. **10 Stratified Clinical Questions (`seed=42`, IDs saved in `data/benchmark/graphrag_10q.json`):**

| No | Scenario Type (`format_laporan.md`) | Example Clinical Query Structure (Doctor Perspective) | Hops |
| :--- | :--- | :--- | :---: |
| 1 | 1-hop fact | Direct DDI severity & mechanism between two prescribed drugs (e.g., `Warfarin` + `Amiodarone`) | 1 |
| 2 | 1-hop fact | Dietary/herbal contraindication for a single drug (e.g., `Simvastatin` + `Grapefruit`) | 1 |
| 3 | 1-hop fact | Cheapest in-stock Indonesian Apotek K24 product (`LocalProduct`) & unit price for a canonical drug (e.g., `Warfarin` or `Pantoprazole`) | 1 |
| 4 | Multi-hop (2-hop) | Shared metabolic `Enzyme` explaining PK collision between two drugs (`Ketoconazole` + `Rifampicin`) | 2 |
| 5 | Multi-hop (2-hop) | Converging `AdverseEffect` triggered by `>= 2` pairs in a regimen (`Warfarin, Aspirin, Amiodarone`) | 2 |
| 6 | Multi-hop (2-hop) | Same-`TherapeuticCategory` approved substitute for a drug with zero conflicts against remaining meds (`Amiodarone` vs `Warfarin, Aspirin, Simvastatin, Omeprazole`) | 2 |
| 7 | Multi-hop (3+ hop) | Regimen-safe drug repurposing (`Disease <- Drug -> Target <- Candidate` with zero `InteractionEvent` against active regimen) | 3+ |
| 8 | Comparison of two entities | Compare two same-class candidates (`Pantoprazole` vs `Dexlansoprazole`, or `Atorvastatin` vs `Pravastatin`) on intra-regimen DDI count AND Indonesian K24 availability/lowest IDR price | 2–3 |
| 9 | Multi-entity list / aggregation | List all drugs in a 5-drug regimen ranked by conflict bottleneck count, or list all converging toxicities | 2 |
| 10 | Constrained query | Find an approved substitute in `Antiarrhythmics, class III` or `Proton pump inhibitors` that satisfies: (a) zero Major/escalated DDI, (b) non-allergic, AND (c) `InStock` at Apotek K24 with price `<= Rp 10,000/unit` | 2–3 |

3. **Blinded Cross-Family LLM-as-Judge (`D.3`):**
   - Use a **different model family** from the generator (e.g., if generator is `qwen3.5:9b`, judge is `gemini-2.5-flash`; if generator is `gemini-2.5-flash`, judge is `qwen3.5:9b`) at `temperature = 0`.
   - Hide configuration labels (`Tanpa RAG` vs `GraphRAG`) and randomize order of the 20 answers (`10 × 2`).
   - Output strict JSON: `{"verdict": "benar" | "salah", "reason": "satu kalimat"}`.
   - Manually audit all **20 verdicts** and report **Judge–Human Agreement %** + error analysis.

4. **Required Outputs (`D.4`–`D.5`):**
   - `results/per_question.csv`: `question_id, scenario_type, question, gold_answers, config, model_answer, em, f1, hit_at_1, judge_verdict, judge_reason, human_verdict, input_tokens, output_tokens, total_tokens`.
   - `results/table1_metrics.csv` (`EM`, `Hit@1`, `Accuracy (judge)` per config) and `results/table2_tokens.csv` (per-question `Masuk`, `Keluar`, `Total`, `Selisih %`, and mean).

---

### C. Multi-Turn Longitudinal Agent & Optimizer Exam ([eval_multiturn.py](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/scripts/eval_multiturn.py))

**Exam question:** *"Across a 4-turn evolving clinical case (Turn 1: conditions/allergies/eGFR; Turn 2: baseline meds; Turn 3: acute drug addition; Turn 4: optimize), does the agent remember prior patient vulnerabilities, escalate `Moderate` risks to `Contraindicated`, and propose allergy-safe Pareto swaps?"*

Already implemented across **12 deterministic trajectories** ([multiturn_trajectories.json](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/data/benchmark/multiturn_trajectories.json)) comparing `A1` (Stateless LLM), `A3` (Unconstrained Text-to-Cypher), `A4_Raw` (Dual-Store MCP), and `A4_Orchestrated` (Dual-Store MCP + `ClinicalOrchestrator`).

---

## 2. What Every Metric Means (Plain English + Analogies)

### A. Shortlist & Ranking Metrics (Repurposing, Substitutes & Question Answering)

Imagine a doctor asks for the safest drug substitute or repurposing candidate out of all **476 drugs** in the graph (or asks a factoid QA question):

- **`Hit@1` — *"Did the #1 top answer hit the bullseye?"***
  - **Analogy:** You ask a specialist for one recommendation, and their very first pick is right.
  - In `format_laporan.md`, `Hit@1 = 1` if the model's primary (first-listed) entity matches the gold answer set (`0` otherwise), averaged over 10 questions.

- **`Hit@3`, `Hit@5` — *"Did the right drug make the top-3 / top-5 shortlist?"***
  - **Analogy:** A prescribing dashboard showing 3–5 safe options for a doctor to choose from based on hospital stock.

- **`MRR` (Mean Reciprocal Rank) — *"How high up is the first right drug?"***
  - **Analogy:** Podium scoring (`1 / rank`). Rank `#1` gets `1.00`, rank `#2` gets `0.50`, rank `#3` gets `0.33`. `MRR = 0.75` means the first correct drug appears between `#1` and `#2` on average.

- **`MAP` (Mean Average Precision) — *"What if a query has multiple valid drugs?"***
  - **Analogy:** `MRR` stops caring once the *first* valid candidate appears. `MAP` requires **all** valid drugs (e.g., all 3 zero-conflict substitutes or all active K24 brands) to be ranked near the top.

---

### B. Exactness, Semantic Accuracy & Token Cost (S2 GraphRAG Report)

- **`Exact Match (EM)` — *"Letter-for-letter match after cleanup"***
  - **Analogy:** An automated scantron grader. Lowercases text, removes punctuation/articles (`a`, `an`, `the`, whitespace) following SQuAD normalization, and awards `1` only if the prediction matches a gold answer string exactly.
  - *Why EM is strict:* If gold is `"Acetylsalicylic acid"` and the model writes `"Aspirin (Acetylsalicylic acid) — Major bleeding risk"`, `EM = 0` even when clinically right—which is why `Hit@1` and `LLM-as-judge` are reported alongside `EM`.

- **`Accuracy (LLM-as-Judge)` — *"Did an independent clinical grader agree the meaning is right?"***
  - **Analogy:** An open-ended exam graded by a second professor from a different department (`cross-family LLM`, `temperature=0`) who does **not** know which student (`Tanpa RAG` vs. `GraphRAG`) wrote which paper (`blinded & randomized`).

- **`Token Overhead (%)` — *"How many extra tokens did GraphRAG cost per question?"***
  - Computed as:
    $$\text{Selisih (\%)} = \frac{\text{Total}_{\text{GraphRAG}} - \text{Total}_{\text{Tanpa RAG}}}{\text{Total}_{\text{Tanpa RAG}}} \times 100\%$$
  - **Why it matters:** A good GraphRAG system retrieves a **compact, relevant subgraph** (hundreds of tokens) rather than dumping raw CSVs (tens of thousands of tokens). Compare `A3` (`9,629.8` tokens/call on `qwen3.5:9b`) vs. `A4_Orchestrated` (`6,516.3` tokens/call).

---

### C. "Needle in a Haystack" & Classification Metrics (DDI Prediction & Clinical Safety)

When predicting hidden DDIs among `476 × 475 / 2 = 113,050` unordered drug pairs (or auditing multi-turn clinical alerts):

- **`AUC-ROC` — *"The 1-on-1 Coin Flip Test"***
  - Pick one random real DDI pair and one random non-DDI pair. `AUC-ROC` (`0.6707` for pure non-DDI topology in [mechanistic_scorer.py](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/scripts/mechanistic_scorer.py)) is the probability the model scores the real DDI higher (`0.50` = random guess).

- **`PR-AUC` (AUPRC) — *"Precision across the ranked warning list"***
  - Focuses strictly on how cleanly real DDIs rise to the top without flooding the doctor with false alarms (alert fatigue). Random `PR-AUC` equals the positive class rate (`0.50` on a balanced 1:1 split; `~0.05–0.10` on sparse unrecorded pairs).

- **`Brier Score` — *"Are the risk probabilities honest?"***
  - Measures calibration: `(predicted_prob - actual_outcome)^2` averaged over all pairs (`0.00` = perfect, `0.25` = uninformative 50/50 guess; current scorer achieves `0.2245`). If the model says `0.72` risk, ~72% of such pairs should truly interact.

- **`Contraindication Prevention Rate` — *"Did we catch patient-specific danger?"***
  - Fraction of `Moderate`/`Unspecified` DDIs that became `Contraindicated (Patient-Escalated)` due to the patient's `PriorADE`, `ConditionRef`, or `eGFR < 60` and were caught.

- **`False-Safety Rate` — *"The most dangerous error (missed Major/Escalated DDI)"***
  - Fraction of `Major` or `Contraindicated` pairs that the system **failed** to flag (`0.000` is required for safe deployment; `A1` zero-tool `qwen3.5:9b` had `1.000`).

- **`Toxicity Convergence F1` — *"Did we spot 2-hop cumulative side effects?"***
  - Harmonic mean of precision and recall on `AdverseEffect` nodes triggered by `>= 2` distinct drug pairs in the same regimen.

- **`Pareto-Valid Swap Rate` — *"Are the proposed replacements both safer AND usable?"***
  - Fraction of optimization runs proposing a same-class substitute that strictly lowers regimen risk **and** avoids all patient allergies (and optionally checks Apotek K24 Indonesian stock).

---

## 3. Quick Cheat Sheet

| Metric | Where Used | Question It Answers | Ideal / Random Floor |
| :--- | :--- | :--- | :--- |
| `EM` | 10-Q GraphRAG | Does normalized text match gold verbatim? | `1.00` (`~0.00` random) |
| `Hit@1` / `Hit@K` | 10-Q + Repurposing | Is a true answer `#1` (or in top `K`)? | `1.00` (`K / N` random) |
| `MRR` / `MAP` | Repurposing / CQ4 | How high are the first / *all* valid drugs? | `1.00` (`~0.02` random) |
| `Accuracy (Judge)` | 10-Q GraphRAG | Does a blinded cross-family judge mark it right? | `1.00` (`~0.00` random) |
| `Token Overhead %` | 10-Q GraphRAG | Extra tokens used by GraphRAG vs. Tanpa RAG | Lower overhead for high accuracy |
| `AUC-ROC` / `PR-AUC` | Mechanistic Scorer | Do true DDIs rank above non-DDIs? | `1.00` (`0.50` / base rate random) |
| `Brier Score` | Mechanistic Scorer | Are predicted risk probabilities well-calibrated? | `0.00` (`0.25` uncalibrated) |
| `K24 Link Precision` | K24 Ingestion | Are Indonesian brands linked to right ingredients? | `>= 0.95` (manual audit) |
| `False-Safety Rate` | Multi-Turn Eval | Share of Major/Escalated DDIs *missed* | **`0.000`** (`1.000` worst) |
| `Convergence F1` | Multi-Turn Eval | Precision/Recall on 2+ pair toxicities | `1.000` |
| `Pareto-Valid Swap` | Multi-Turn Eval | Safer, allergy-free, valid class swaps | `1.000` |

---

## 4. Implementation Sequence to Complete All Evaluations

1. **`scripts/eval_kg_accuracy.py` (Graph Accuracy & K24 Audit):**
   - Run leave-one-out `INDICATED_FOR` repurposing ranking (`Hit@1`, `Hit@3`, `Hit@5`, `MRR`, `MAP`).
   - Run `ddi_holdout.json` + unseen pair ranking (`AUC-ROC`, `PR-AUC`, `P@10`, `P@25`, `Recall@50`).
   - Export `60` matched + `20` unmatched K24 rows to `results/k24_linking_audit.csv` for quick manual precision/recall grading.
2. **`scripts/eval_graphrag_report.py` (S2 Report Generator):**
   - Freeze 10 stratified clinician questions (`data/benchmark/graphrag_10q.json`, `seed=42`) spanning 1-hop, 2-hop, 3+ hop, entity comparison, aggregation, and Indonesian K24 constraints.
   - Run **`Tanpa RAG`** vs. **`GraphRAG`** (`temperature=0`, same generator LLM) + **1 hop/retrieval ablation**, collecting exact API token counts.
   - Run **blinded randomized cross-family `LLM-as-judge`** (`temperature=0`) and export `results/per_question.csv`, `results/table1_metrics.csv`, and `results/table2_tokens.csv`.
3. **Full 12-Trajectory Sweep (`scripts/eval_multiturn.py`):**
   - Run `--max-trajectories 12` on `qwen3.5:9b` (`A1`, `A3`, `A4_Raw`, `A4_Orchestrated`) to finalize the longitudinal safety table in [data/benchmark/results_summary.md](file:///d:/Tugas%20Kuliah/S2/Graf/RelateDB/data/benchmark/results_summary.md).


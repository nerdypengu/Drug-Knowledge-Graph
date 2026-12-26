# Knowledge Graph Accuracy & Ranking Verification

## 1. Held-Out DDI Edge Prediction (80/20 Edge-Masked Split, Non-DDI Features Only)
- `ddi_holdout.json` cohort coverage: **30/30** pairs present in `polypharmacy.rl`

| Method | Test Pairs | Positives | AUC-ROC | PR-AUC | Brier | P@10 | P@100 | Recall@100 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Calibrated_HGB_NonDDI | 18000 | 3000 | 0.6961 | 0.3835 | 0.2139 | 0.9000 | 0.8800 | 0.0293 |
| Raw_SharedCount_Baseline | 18000 | 3000 | 0.6132 | 0.2601 | - | 0.9000 | 0.7200 | 0.0240 |

## 2. Leave-One-Out Drug Repurposing Ranking (CQ7)

| Method | Masked Cases | Hit@1 | Hit@3 | Hit@5 | Hit@10 | MRR | AUC-ROC | PR-AUC |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CQ7_SharedTarget_Bridge | 120 | 0.0500 | 0.0750 | 0.0917 | 0.1417 | 0.0883 | 0.8305 | 0.0883 |
| Target_MaxJaccard | 120 | 0.0917 | 0.1333 | 0.1500 | 0.2083 | 0.1450 | 0.8489 | 0.1450 |
| Degree_Only_Baseline | 120 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0094 | 0.5117 | 0.0093 |

## 3. Indonesian Apotek K24 Entity-Linking Audit Export
- Total scraped: **963** | Linked to DrugBank nodes: **812**
- Stratified sample exported for manual audit: `D:\Tugas Kuliah\S2\Graf\RelateDB\results\k24_linking_audit.csv` (80 rows)

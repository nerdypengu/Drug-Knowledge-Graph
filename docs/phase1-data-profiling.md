# Phase 1: Raw Dataset Profiling Report

Generated from `scripts/profile_data.py` against `Dataset/Raw/` on 2026-12-06.

## 1. File Inventory & Row Counts

| File | Format | Size (bytes) | Records / Rows | Fields / Columns | Null Summary |
| :--- | :--- | ---: | ---: | ---: | :--- |
| `db_drug_interactions.csv` | CSV | 22,081,193 | 191,541 | 3 | 0.00% across all columns |
| `drugbank_clean.csv` | CSV | 41,832,514 | 16,762 | 40 | See Section 2 |
| `Drug to Food interactions Dataset.json` | JSON list | 602,302 | 1,423 drugs (2,512 bullets) | 3 | 0.00% across all fields |
| `DDI Database.json` | JSON dict | 84,306 | 180 (`major=63`, `moderate=52`, `minor=65`) | 8 (+ `_severity_bucket`) | 0.00% across all fields |
| `Readme.md` | Markdown | 1,741 | — | — | Dataset schema notes for `drugbank_clean.csv` |

---

## 2. Schema & Null Rates (`drugbank_clean.csv`)

Total rows: **16,762** (representing **15,235** unique normalized drug names).

| Column | Nulls / Total | Null Rate | Notes |
| :--- | ---: | ---: | :--- |
| `drugbank-id`, `name` | 596 / 16,762 | 3.56% | Blank rows are XML flattening overflow/stub rows |
| `type`, `created`, `updated`, `groups` | 1,527 / 16,762 | 9.11% | 15,235 full drug rows vs. 1,527 stub rows |
| `description` | 3,833 / 16,762 | 22.87% | |
| `average-mass`, `monoisotopic-mass` | 5,176 / 16,762 | 30.88% | |
| `targets` | 8,895 / 16,762 | 53.07% | 7,867 non-empty rows |
| `drug-interactions` | 12,284 / 16,762 | 73.28% | |
| `indication` | 12,588 / 16,762 | 75.10% | 4,174 non-empty rows |
| `atc-codes` | 13,359 / 16,762 | 79.70% | 3,403 non-empty rows (covers 1,566 / 1,701 DDI drugs) |
| `enzymes` | 14,461 / 16,762 | 86.27% | |
| `food-interactions` | 15,384 / 16,762 | 91.78% | |
| `transporters` | 15,677 / 16,762 | 93.53% | |
| `ahfs-codes` | 16,762 / 16,762 | 100.00% | Empty across entire dump |

### DrugBank `groups` Distribution
- `experimental`: 6,713
- `investigational`: 5,935
- `approved`: 4,304
- `vet_approved`: 425
- `withdrawn`: 316
- `illicit`: 205
- `nutraceutical`: 134

---

## 3. Normalized Drug-Name Join Overlap

Normalization used: `strip().lower()` + collapsing internal whitespace.

- **Core DDI (`db_drug_interactions.csv`):**
  - Unique normalized drugs: **1,701** (`Drug 1`: 1,634; `Drug 2`: 1,606)
  - Unique unordered pairs: **191,135** across **191,541** rows
- **DDI ↔ DrugBank 5.1.10 (`drugbank_clean.csv`):**
  - Drug overlap (all DrugBank drugs): **1,701 / 1,701 (100.00%)** — 0 missing drugs
  - Drug overlap (`approved` group): **1,579 / 1,701 (92.83%)**
  - DDI pairs where both drugs match DrugBank (all): **191,541 / 191,541 (100.00%)**
  - DDI pairs where both drugs match DrugBank (`approved`): **171,908 / 191,541 (89.75%)**
  - DDI drugs with non-empty `atc-codes`: **1,566 / 1,701 (92.06%)**
- **Drug-Food JSON (`Drug to Food interactions Dataset.json`):**
  - Unique drugs: **1,423** (total bullets: **2,512**)
  - Overlap with DDI drugs: **978 / 1,423 (68.73%)**
  - Overlap with DrugBank (all): **1,412 / 1,423 (99.23%)**
- **Severity & Benchmark JSON (`DDI Database.json`):**
  - Unique drugs: **210** across **180** records (**172** unique unordered pairs)
  - Overlap with DDI drugs: **179 / 210 (85.24%)**
  - Overlap with DrugBank (all): **191 / 210 (90.95%)**
  - Unordered pair overlap with `db_drug_interactions.csv`: **114 / 172**

---

## 4. Top 15 Regex Sentence Templates in `Interaction Description`

Across **191,541** rows, replacing `<DRUG_1>` and `<DRUG_2>` (case-insensitive, longest-match-first) yields **86** distinct exact templates. The **top 15 templates cover 90.63% (173,589 rows)**:

| Rank | Count | % | Cum % | Template |
| ---: | ---: | ---: | ---: | :--- |
| 1 | 60,722 | 31.70% | 31.70% | `The risk or severity of adverse effects can be increased when <DRUG_1> is combined with <DRUG_2>.` |
| 2 | 34,313 | 17.91% | 49.62% | `The metabolism of <DRUG_2> can be decreased when combined with <DRUG_1>.` |
| 3 | 23,756 | 12.40% | 62.02% | `The serum concentration of <DRUG_2> can be increased when it is combined with <DRUG_1>.` |
| 4 | 9,415 | 4.92% | 66.93% | `The serum concentration of <DRUG_2> can be decreased when it is combined with <DRUG_1>.` |
| 5 | 8,397 | 4.38% | 71.32% | `<DRUG_1> may increase the hypotensive activities of <DRUG_2>.` |
| 6 | 7,780 | 4.06% | 75.38% | `The therapeutic efficacy of <DRUG_2> can be decreased when used in combination with <DRUG_1>.` |
| 7 | 6,140 | 3.21% | 78.59% | `<DRUG_1> may increase the QTc-prolonging activities of <DRUG_2>.` |
| 8 | 5,413 | 2.83% | 81.41% | `<DRUG_1> may increase the central nervous system depressant (CNS depressant) activities of <DRUG_2>.` |
| 9 | 5,000 | 2.61% | 84.02% | `The metabolism of <DRUG_2> can be increased when combined with <DRUG_1>.` |
| 10 | 3,155 | 1.65% | 85.67% | `<DRUG_1> may increase the anticoagulant activities of <DRUG_2>.` |
| 11 | 3,089 | 1.61% | 87.28% | `<DRUG_1> may decrease the antihypertensive activities of <DRUG_2>.` |
| 12 | 2,109 | 1.10% | 88.38% | `<DRUG_1> may increase the hypoglycemic activities of <DRUG_2>.` |
| 13 | 1,824 | 0.95% | 89.33% | `<DRUG_1> may decrease the excretion rate of <DRUG_2> which could result in a higher serum level.` |
| 14 | 1,277 | 0.67% | 90.00% | `<DRUG_1> may increase the bradycardic activities of <DRUG_2>.` |
| 15 | 1,204 | 0.63% | 90.63% | `<DRUG_1> may increase the hypokalemic activities of <DRUG_2>.` |


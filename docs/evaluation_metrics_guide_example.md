# Evaluation & Metrics Guide (Plain English + Analogies)

This guide explains how **Rintis-Graph** runs its two offline benchmarks (`scripts/evaluate_fastrp.py` and `scripts/evaluate_gaps.py`) and what every metric in `fastrp_evaluation_results.csv` and `gap_evaluation_results.csv` means.

---

## 1. How the Evaluations Work ("Hidden-Answer Exam")

Both benchmarks work like a blind exam: they **hide part of the real Neo4j data**, ask each method to rank its best guesses, and check how well those guesses match reality.

### A. Supervisor Recommendation (`scripts/evaluate_fastrp.py`)
**Exam question:** *"Here is a thesis's title, abstract, and topics—with its supervisor erased. Can the model rank the true supervisor near #1 out of all 40 lecturers?"*

1. **5-Fold Split:** Shuffles all `1,038` theses (`seed=42`) and splits them into 5 equal groups (~`207–208` theses per fold). Each round holds out 1 group (`20%` test) and trains on the other 4 (`80%` train).
2. **Hide `SUPERVISED` edges:** Builds a temporary in-memory GDS graph where `SUPERVISED` edges for the `20%` test theses are removed (`WHERE NOT t.uri IN $test_theses`). The test theses keep their `text_pca`, `HAS_TOPIC`, and `SIMILAR_THESIS` links—simulating a new student who has an abstract/topic, just no advisor yet.
3. **Score `~207 × 40` pairs:** Each of the 8 methods produces a score matrix (1 row per test thesis, 1 column per lecturer).
4. **Grade & Average:** Ranks the 40 lecturers for every test thesis, grades each fold (`fastrp_evaluation_folds.csv`), and averages across all 5 folds as `mean ± std` (`fastrp_evaluation_results.csv`).

### B. Research Gap Detection (`scripts/evaluate_gaps.py`)
**Exam question:** *"Freeze time at the end of 2024. Looking only at topic pairs that have NEVER appeared together on a thesis yet, can the model predict which pairs will appear together for the first time in 2025–2026?"*

1. **Temporal Split:** Uses `t.year <= 2024` (`677` theses) as the past training graph and hides all `2025–2026` theses (`361` theses) as the future test key.
2. **Filter Candidate Pairs:** From `512` active topics (`>= 2` theses in `<= 2024`), removes pairs that already co-occurred in `<= 2024`, `SIMILAR_TOPIC` links, and near-synonyms (`qwen3_similarity >= 0.70`), leaving **`127,797` candidate zero-co-occurrence pairs**.
3. **Ground Truth:** Marks any candidate pair that co-occurs on at least one `2025–2026` thesis as `1` (**`222` positives**, `0.1737%` base rate); the rest are `0`.
4. **Rank & Export:** Sorts all `127,797` pairs from highest predicted score to lowest, reports precision/hits/AUC (`gap_evaluation_results.csv`), and exports the top 30 predictions (`gap_top_predictions.csv`).

---

## 2. What Every Metric Means

### A. Shortlist Metrics (Supervisor Recommendation)

Imagine a student needs an advisor out of **40 lecturers**, and the system hands them a ranked list from `#1` to `#40`.

- **`Hit@1`, `Hit@3`, `Hit@5` — *"Did the right person make the shortlist?"***
  - **Analogy:** A restaurant app recommending places to eat.
  - **`Hit@1`** (`0.5375` = **53.8%**): You pick the **#1** spot and it is the right advisor more than half the time (random guess $\approx 2.5\%–3.3\%$).
  - **`Hit@3`** (`0.7833` = **78.3%**) & **`Hit@5`** (`0.8603` = **86.0%**): A true supervisor is inside the top-3 or top-5 shortlist nearly 4 out of 5 / 9 out of 10 times.

- **`MRR` (Mean Reciprocal Rank) — *"How high up is the first right answer?"***
  - **Analogy:** An Olympic podium score (`1 / rank`). Rank 1 earns `1.0`, rank 2 earns `1/2 = 0.50`, rank 3 earns `1/3 = 0.33`, rank 10 earns `0.10`.
  - **`0.6764`** means on average the first true supervisor sits around **rank 1.5** (between `#1` and `#2`).

- **`MAP` (Mean Average Precision) — *"What if there are two advisors (co-supervisors)?"***
  - **Analogy:** `MRR` stops caring once it finds the *first* right advisor. `MAP` is stricter: if a thesis has 2 supervisors, you only get full marks if **both** are near the top.
  - That is why `MAP` (`0.6356`) is slightly lower than `MRR` (`0.6764`): placing *both* co-supervisors at the top is harder than placing just one.

---

### B. "Needle in a Haystack" Metrics (Gap Detection)

In the gap backtest, there are **`127,797`** candidate pairs and only **`222`** real future intersections (`0.1737%`).

- **`Precision@K` (`P@10`, `P@25`, `P@50`, `P@100`) & `Hits@K` — *"How much gold in your top K picks?"***
  - **Analogy:** Someone hides 222 gold coins inside 127,797 sealed boxes, and you only have time to open your **top 10** favorite boxes.
  - **`P@10 = 0.30`** (**30%**): **3 out of the 10** boxes you opened held real gold (`Hits@100 = 5` means **5** of the top 100 boxes held gold, `P@100 = 0.05`). By pure luck, `P@10` would average `0.017` out of 10 (~0%).

- **`Recall@K` (`Recall@50`, `Recall@100`) — *"Of ALL the gold out there, how much did you catch?"***
  - **Analogy:** You opened 100 boxes and found 5 coins out of **222 total coins** across the entire field (`5 / 222 = 0.0225` = **2.25%**).
  - `Recall@100` looks small *only* because you stopped after checking 100 boxes when 222 total coins exist (even an oracle could at most catch `100 / 222 = 45%`).

---

### C. Overall Ranking & Classification Metrics (Both Tests)

- **`AUC-ROC` — *"The 1-on-1 Coin Flip Test"***
  - **Analogy:** Pick **one random true match** and **one random wrong match** out of a hat. What is the probability the model scored the true match higher?
  - `0.50` = random coin flip; `0.9189` (supervisors) / `0.8558` (gaps) means **~92% / ~86% of the time**, a true match outscores a non-match.
  - *Caveat:* When most negatives are obviously unrelated, beating them is easy—so `AUC-ROC` can look optimistic even if the very top 10 has noise.

- **`PR-AUC` — *"The Strict Needle-in-a-Haystack Grade"***
  - **Analogy:** Ignores the boring obvious negatives and asks: *"As I walk down your ranked list from `#1` onward, how often am I hitting real positives vs. false alarms?"*
  - **Rule of thumb:** Random `PR-AUC` equals the **positive rate**:
    - Supervisors (~`3%` positive): random $\approx 0.033$.
    - Gaps (`0.17%` positive): random $\approx 0.0017$, so `0.0236` is **~13.6× better than random**.

- **`PR-AUC (z-scored)` — *"Grading on a Curve per Thesis"***
  - **Analogy:** Teacher A grades from `70–95` while Teacher B grades from `40–65`. If you mix all students into one spreadsheet without curving, Teacher A's *worst* student (`70`) beats Teacher B's *best* student (`65`).
  - Raw cosine similarities behave the same way across different theses. **Z-scoring** converts each thesis's 40 lecturer scores to *"how many standard deviations above average for THIS thesis?"* before pooling—fixing cross-thesis scale bias (for example, `text_only_qwen3` jumped from `0.3224` raw to `0.4799` z-scored).

---

## 3. Quick Cheat Sheet

| Metric | Question it answers | Range & Random floor |
|---|---|---|
| `Hit@K` | Is a true advisor in the top `K`? | `0–1` (`K / 40` for 1 advisor) |
| `MRR` | How high is the *first* true advisor? | `0–1` (~`0.11` random) |
| `MAP` | Are *all* co-supervisors ranked high? | `0–1` (~`0.11` random) |
| `P@K` / `Hits@K` | How many top-`K` gap picks came true? | `0–1` (`0.0017` random) |
| `Recall@K` | Share of all 222 future gaps caught in top `K` | `0–1` (`K / 127,797` random) |
| `AUC-ROC` | Does a random positive beat a random negative? | `0–1` (`0.50` random) |
| `PR-AUC` | Precision across the pooled list | `0–1` (equals positive rate) |
| `PR-AUC (z)` | `PR-AUC` after curving each thesis's scores | `0–1` (equals positive rate) |


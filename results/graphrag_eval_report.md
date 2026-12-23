# Hasil Evaluasi GraphRAG 10 Pertanyaan (Format Laporan S2)
- **Generator LLM (temperature=0):** `qwen3.5:9b`
- **Blinded Cross-Family LLM-as-Judge (temperature=0):** `gemini-2.5-flash`
- **Seed acak:** `42`

## Tabel 1. Ringkasan Metrik pada 10 Pertanyaan
| Konfigurasi | EM | Hit@1 | Accuracy (Judge) | Mean F1 |
| :--- | ---: | ---: | ---: | ---: |
| Tanpa_RAG | 0.000 | 0.100 | 0.200 | 0.142 |
| GraphRAG_1Hop | 0.000 | 0.200 | 0.400 | 0.170 |
| GraphRAG | 0.500 | 0.600 | 1.000 | 0.675 |

## Tabel 2. Jumlah Token per Pertanyaan (Tanpa RAG vs. GraphRAG)
| No | Masuk (Tanpa) | Keluar (Tanpa) | Total (Tanpa) | Masuk (GraphRAG) | Keluar (GraphRAG) | Total (GraphRAG) | Selisih (%) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 174 | 82 | 256 | 257 | 42 | 299 | 16.8% |
| 2 | 166 | 70 | 236 | 236 | 55 | 291 | 23.31% |
| 3 | 180 | 49 | 229 | 305 | 59 | 364 | 58.95% |
| 4 | 173 | 76 | 249 | 319 | 36 | 355 | 42.57% |
| 5 | 181 | 66 | 247 | 244 | 45 | 289 | 17.0% |
| 6 | 191 | 58 | 249 | 286 | 62 | 348 | 39.76% |
| 7 | 197 | 35 | 232 | 447 | 57 | 504 | 117.24% |
| 8 | 200 | 131 | 331 | 370 | 98 | 468 | 41.39% |
| 9 | 189 | 69 | 258 | 310 | 38 | 348 | 34.88% |
| 10 | 254 | 97 | 351 | 508 | 75 | 583 | 66.1% |
| Rata-rata | 190.5 | 73.3 | 263.8 | 328.2 | 56.7 | 384.9 | 45.91% |

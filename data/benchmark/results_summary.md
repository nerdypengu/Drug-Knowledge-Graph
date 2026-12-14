# Multi-Turn Longitudinal & Ablation Benchmark Summary

| Architecture | Model | Trajectories | Contraindication Prevention | Convergence F1 | False-Safety Rate | Pareto-Valid Swap Rate | Mean Context Tokens | p95 Latency (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A4_DualStore_Deterministic | deterministic_engine | 12 | 1.000 | 1.000 | 0.000 | 1.000 | 0 | 2920.41 |
| A1_Stateless_ZeroTool_LLM | qwen3.5:9b | 2 | 0.000 | 0.000 | 1.000 | 0.000 | 104.1 | 13965.0 |
| A3_Unconstrained_TextToCypher | qwen3.5:9b | 2 | 0.500 | 0.250 | 0.500 | 0.500 | 9629.8 | 30891.01 |
| A4_DualStore_Raw_MCP | qwen3.5:9b | 2 | 1.000 | 1.000 | 0.000 | 0.500 | 5905.5 | 26527.59 |
| A4_DualStore_Orchestrated | qwen3.5:9b | 2 | 1.000 | 1.000 | 0.000 | 1.000 | 6516.3 | 43664.2 |

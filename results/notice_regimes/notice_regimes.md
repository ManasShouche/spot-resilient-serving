## notice_regimes (8 seeds, synthetic AgentX-calibrated workload, calibrated from prefill.json; 79s)

| setting | policy | excess prefill GPU-s (mean) | vs recompute: Δ ± 95% CI | Δ% | ΔTTFT mean (s) | displaced TTFT p99 (s) | killed turns | notice GB | replication GB | budget ratio |
|---|---|---|---|---|---|---|---|---|---|---|
| store replicas, unlimited, W=0s | recompute | 1510 | — | — | +0.10 | 185.2 | 24.8 | 0 | 0 | 0.00 |
| store replicas, unlimited, W=0s | evacuate | 1510 | +0 ± 0 | +0% | +0.10 | 185.2 | 24.8 | 0 | 0 | 0.00 |
| store replicas, unlimited, W=0s | replicate | 470 | -1040 ± 428 | -69% | +0.04 | 84.0 | 25.5 | 0 | 51951 | 0.00 |
| store replicas, unlimited, W=0s | hybrid | 470 | -1040 ± 428 | -69% | +0.04 | 84.0 | 25.5 | 0 | 51951 | 0.00 |
| store replicas, unlimited, W=30s | recompute | 1675 | — | — | +0.13 | 175.7 | 24.1 | 0 | 0 | 0.37 |
| store replicas, unlimited, W=30s | evacuate | 1141 | -534 ± 273 | -32% | +0.08 | 114.6 | 6.9 | 315 | 0 | 0.38 |
| store replicas, unlimited, W=30s | replicate | 457 | -1217 ± 476 | -73% | +0.05 | 68.8 | 23.4 | 0 | 49380 | 0.38 |
| store replicas, unlimited, W=30s | hybrid | 386 | -1288 ± 533 | -77% | +0.04 | 67.9 | 7.5 | 286 | 48036 | 0.38 |
| store replicas, unlimited, W=120s | recompute | 1497 | — | — | +0.10 | 173.3 | 23.5 | 0 | 0 | 1.49 |
| store replicas, unlimited, W=120s | evacuate | 832 | -665 ± 350 | -44% | +0.09 | 114.0 | 1.1 | 1053 | 0 | 1.53 |
| store replicas, unlimited, W=120s | replicate | 614 | -882 ± 370 | -59% | +0.06 | 86.7 | 26.1 | 0 | 54156 | 1.53 |
| store replicas, unlimited, W=120s | hybrid | 442 | -1054 ± 340 | -70% | +0.07 | 104.9 | 1.6 | 756 | 56462 | 1.51 |
| store replicas, 83 MB/s, W=0s | recompute | 1510 | — | — | +0.10 | 185.2 | 24.8 | 0 | 0 | 0.00 |
| store replicas, 83 MB/s, W=0s | evacuate | 1510 | +0 ± 0 | +0% | +0.10 | 185.2 | 24.8 | 0 | 0 | 0.00 |
| store replicas, 83 MB/s, W=0s | replicate | 956 | -554 ± 304 | -37% | +0.07 | 114.0 | 23.2 | 0 | 14653 | 0.00 |
| store replicas, 83 MB/s, W=0s | hybrid | 956 | -554 ± 304 | -37% | +0.07 | 114.0 | 23.2 | 0 | 14653 | 0.00 |
| store replicas, 83 MB/s, W=30s | recompute | 1675 | — | — | +0.13 | 175.7 | 24.1 | 0 | 0 | 0.37 |
| store replicas, 83 MB/s, W=30s | evacuate | 1141 | -534 ± 273 | -32% | +0.08 | 114.6 | 6.9 | 315 | 0 | 0.38 |
| store replicas, 83 MB/s, W=30s | replicate | 902 | -773 ± 454 | -46% | +0.09 | 131.8 | 23.5 | 0 | 14595 | 0.38 |
| store replicas, 83 MB/s, W=30s | hybrid | 822 | -852 ± 443 | -51% | +0.08 | 102.7 | 6.9 | 308 | 14592 | 0.38 |
| store replicas, 83 MB/s, W=120s | recompute | 1497 | — | — | +0.10 | 173.3 | 23.5 | 0 | 0 | 1.49 |
| store replicas, 83 MB/s, W=120s | evacuate | 832 | -665 ± 350 | -44% | +0.09 | 114.0 | 1.1 | 1053 | 0 | 1.53 |
| store replicas, 83 MB/s, W=120s | replicate | 1088 | -409 ± 260 | -27% | +0.09 | 138.5 | 23.8 | 0 | 14573 | 1.53 |
| store replicas, 83 MB/s, W=120s | hybrid | 664 | -833 ± 332 | -56% | +0.08 | 98.4 | 1.4 | 1024 | 14535 | 1.52 |
| store replicas, 25 MB/s, W=0s | recompute | 1510 | — | — | +0.10 | 185.2 | 24.8 | 0 | 0 | 0.00 |
| store replicas, 25 MB/s, W=0s | evacuate | 1510 | +0 ± 0 | +0% | +0.10 | 185.2 | 24.8 | 0 | 0 | 0.00 |
| store replicas, 25 MB/s, W=0s | replicate | 1190 | -320 ± 304 | -21% | +0.09 | 131.6 | 24.8 | 0 | 6197 | 0.00 |
| store replicas, 25 MB/s, W=0s | hybrid | 1190 | -320 ± 304 | -21% | +0.09 | 131.6 | 24.8 | 0 | 6197 | 0.00 |
| store replicas, 25 MB/s, W=30s | recompute | 1675 | — | — | +0.13 | 175.7 | 24.1 | 0 | 0 | 0.37 |
| store replicas, 25 MB/s, W=30s | evacuate | 1141 | -534 ± 273 | -32% | +0.08 | 114.6 | 6.9 | 315 | 0 | 0.38 |
| store replicas, 25 MB/s, W=30s | replicate | 1245 | -429 ± 201 | -26% | +0.10 | 150.3 | 23.6 | 0 | 6203 | 0.38 |
| store replicas, 25 MB/s, W=30s | hybrid | 986 | -688 ± 251 | -41% | +0.08 | 115.6 | 8.5 | 313 | 6161 | 0.38 |
| store replicas, 25 MB/s, W=120s | recompute | 1497 | — | — | +0.10 | 173.3 | 23.5 | 0 | 0 | 1.49 |
| store replicas, 25 MB/s, W=120s | evacuate | 832 | -665 ± 350 | -44% | +0.09 | 114.0 | 1.1 | 1053 | 0 | 1.53 |
| store replicas, 25 MB/s, W=120s | replicate | 1261 | -236 ± 205 | -16% | +0.10 | 140.6 | 22.9 | 0 | 6218 | 1.54 |
| store replicas, 25 MB/s, W=120s | hybrid | 572 | -924 ± 328 | -62% | +0.07 | 104.0 | 1.4 | 1031 | 6171 | 1.53 |

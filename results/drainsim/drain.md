| per-replica rate | notice | replacement after | arm | goodput lost, 20 min after drain (% of A) | collapsed (tail < 70% of A) | persistently degraded | moved GB | survivor sessions evicted by moves |
|---|---|---|---|---|---|---|---|---|
| 0.025 | 30 s | 300 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 30 s | 300 s | B drain, move nothing | +0.0 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 30 s | 300 s | C drain, move 25% (recent first) | +0.0 ± 0.1 | 0/20 | 0/20 | 1 | 0.0 |
| 0.025 | 30 s | 300 s | D drain, move all that fits in notice (recent first) | -0.1 ± 0.1 | 0/20 | 0/20 | 10 | 0.0 |
| 0.025 | 30 s | 300 s | D' drain, move only into free space | -0.1 ± 0.1 | 0/20 | 0/20 | 10 | 0.0 |
| 0.025 | 30 s | 300 s | E drain, budgeter, move nothing | +0.1 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 30 s | 300 s | F drain, budgeter + move all | -0.0 ± 0.1 | 0/20 | 0/20 | 10 | 0.0 |
| 0.025 | 30 s | 900 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 30 s | 900 s | B drain, move nothing | +1.7 ± 3.4 | 1/20 | 0/20 | 0 | 0.0 |
| 0.025 | 30 s | 900 s | C drain, move 25% (recent first) | +1.6 ± 3.4 | 1/20 | 0/20 | 1 | 0.0 |
| 0.025 | 30 s | 900 s | D drain, move all that fits in notice (recent first) | +1.9 ± 3.4 | 1/20 | 0/20 | 10 | 0.0 |
| 0.025 | 30 s | 900 s | D' drain, move only into free space | +1.9 ± 3.4 | 1/20 | 0/20 | 10 | 0.0 |
| 0.025 | 30 s | 900 s | E drain, budgeter, move nothing | +0.1 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 30 s | 900 s | F drain, budgeter + move all | +0.0 ± 0.1 | 0/20 | 0/20 | 10 | 0.0 |
| 0.025 | 120 s | 300 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 300 s | B drain, move nothing | +0.0 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 300 s | C drain, move 25% (recent first) | +0.0 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 300 s | D drain, move all that fits in notice (recent first) | +0.1 ± 0.1 | 0/20 | 0/20 | 6 | 0.0 |
| 0.025 | 120 s | 300 s | D' drain, move only into free space | +0.1 ± 0.1 | 0/20 | 0/20 | 6 | 0.0 |
| 0.025 | 120 s | 300 s | E drain, budgeter, move nothing | +0.0 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 300 s | F drain, budgeter + move all | +0.1 ± 0.1 | 0/20 | 0/20 | 6 | 0.0 |
| 0.025 | 120 s | 900 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 900 s | B drain, move nothing | +1.6 ± 3.3 | 1/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 900 s | C drain, move 25% (recent first) | +1.6 ± 3.3 | 1/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 900 s | D drain, move all that fits in notice (recent first) | +1.6 ± 3.2 | 1/20 | 0/20 | 6 | 0.0 |
| 0.025 | 120 s | 900 s | D' drain, move only into free space | +1.6 ± 3.2 | 1/20 | 0/20 | 6 | 0.0 |
| 0.025 | 120 s | 900 s | E drain, budgeter, move nothing | -0.0 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.025 | 120 s | 900 s | F drain, budgeter + move all | +0.2 ± 0.2 | 0/20 | 0/20 | 6 | 0.0 |
| 0.030 | 30 s | 300 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 30 s | 300 s | B drain, move nothing | +5.6 ± 6.1 | 3/20 | 2/20 | 0 | 0.0 |
| 0.030 | 30 s | 300 s | C drain, move 25% (recent first) | +5.7 ± 6.0 | 3/20 | 2/20 | 1 | 0.0 |
| 0.030 | 30 s | 300 s | D drain, move all that fits in notice (recent first) | +4.0 ± 5.3 | 2/20 | 1/20 | 13 | 0.2 |
| 0.030 | 30 s | 300 s | D' drain, move only into free space | +4.0 ± 5.3 | 2/20 | 1/20 | 13 | 0.0 |
| 0.030 | 30 s | 300 s | E drain, budgeter, move nothing | +0.1 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 30 s | 300 s | F drain, budgeter + move all | +0.0 ± 0.2 | 0/20 | 0/20 | 13 | 0.1 |
| 0.030 | 30 s | 900 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 30 s | 900 s | B drain, move nothing | +18.9 ± 8.3 | 10/20 | 1/20 | 0 | 0.0 |
| 0.030 | 30 s | 900 s | C drain, move 25% (recent first) | +18.8 ± 8.3 | 10/20 | 1/20 | 1 | 0.0 |
| 0.030 | 30 s | 900 s | D drain, move all that fits in notice (recent first) | +19.8 ± 8.1 | 12/20 | 3/20 | 13 | 0.2 |
| 0.030 | 30 s | 900 s | D' drain, move only into free space | +19.8 ± 8.1 | 12/20 | 3/20 | 13 | 0.0 |
| 0.030 | 30 s | 900 s | E drain, budgeter, move nothing | +2.2 ± 1.3 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 30 s | 900 s | F drain, budgeter + move all | +2.5 ± 1.4 | 0/20 | 0/20 | 13 | 0.1 |
| 0.030 | 120 s | 300 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 120 s | 300 s | B drain, move nothing | +3.7 ± 4.0 | 3/20 | 3/20 | 0 | 0.0 |
| 0.030 | 120 s | 300 s | C drain, move 25% (recent first) | +3.7 ± 4.0 | 3/20 | 3/20 | 0 | 0.0 |
| 0.030 | 120 s | 300 s | D drain, move all that fits in notice (recent first) | +3.1 ± 4.1 | 2/20 | 2/20 | 11 | 0.2 |
| 0.030 | 120 s | 300 s | D' drain, move only into free space | +3.2 ± 4.2 | 2/20 | 2/20 | 10 | 0.0 |
| 0.030 | 120 s | 300 s | E drain, budgeter, move nothing | +0.1 ± 0.1 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 120 s | 300 s | F drain, budgeter + move all | +0.1 ± 0.1 | 0/20 | 0/20 | 10 | 0.1 |
| 0.030 | 120 s | 900 s | A no drain | +0.0 ± 0.0 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 120 s | 900 s | B drain, move nothing | +16.8 ± 7.9 | 9/20 | 0/20 | 0 | 0.0 |
| 0.030 | 120 s | 900 s | C drain, move 25% (recent first) | +16.7 ± 7.8 | 9/20 | 0/20 | 0 | 0.0 |
| 0.030 | 120 s | 900 s | D drain, move all that fits in notice (recent first) | +17.4 ± 7.6 | 9/20 | 0/20 | 11 | 0.2 |
| 0.030 | 120 s | 900 s | D' drain, move only into free space | +17.4 ± 7.6 | 9/20 | 0/20 | 10 | 0.0 |
| 0.030 | 120 s | 900 s | E drain, budgeter, move nothing | +2.1 ± 1.2 | 0/20 | 0/20 | 0 | 0.0 |
| 0.030 | 120 s | 900 s | F drain, budgeter + move all | +2.1 ± 1.2 | 0/20 | 0/20 | 10 | 0.1 |
| 0.035 | 30 s | 300 s | A no drain | +0.0 ± 0.0 | 0/20 | 1/20 | 0 | 0.0 |
| 0.035 | 30 s | 300 s | B drain, move nothing | +29.8 ± 9.9 | 12/20 | 10/20 | 0 | 0.0 |
| 0.035 | 30 s | 300 s | C drain, move 25% (recent first) | +29.6 ± 9.9 | 12/20 | 10/20 | 1 | 0.0 |
| 0.035 | 30 s | 300 s | D drain, move all that fits in notice (recent first) | +29.2 ± 10.0 | 12/20 | 12/20 | 12 | 0.1 |
| 0.035 | 30 s | 300 s | D' drain, move only into free space | +29.2 ± 10.0 | 12/20 | 12/20 | 11 | 0.0 |
| 0.035 | 30 s | 300 s | E drain, budgeter, move nothing | +0.5 ± 0.4 | 0/20 | 0/20 | 0 | 0.0 |
| 0.035 | 30 s | 300 s | F drain, budgeter + move all | +0.6 ± 0.5 | 0/20 | 0/20 | 14 | 0.1 |
| 0.035 | 30 s | 900 s | A no drain | +0.0 ± 0.0 | 0/20 | 1/20 | 0 | 0.0 |
| 0.035 | 30 s | 900 s | B drain, move nothing | +44.4 ± 6.0 | 18/20 | 0/20 | 0 | 0.0 |
| 0.035 | 30 s | 900 s | C drain, move 25% (recent first) | +44.1 ± 6.0 | 18/20 | 0/20 | 1 | 0.0 |
| 0.035 | 30 s | 900 s | D drain, move all that fits in notice (recent first) | +42.3 ± 7.2 | 18/20 | 1/20 | 12 | 0.1 |
| 0.035 | 30 s | 900 s | D' drain, move only into free space | +42.3 ± 7.2 | 18/20 | 1/20 | 11 | 0.0 |
| 0.035 | 30 s | 900 s | E drain, budgeter, move nothing | +8.7 ± 2.5 | 0/20 | 0/20 | 0 | 0.0 |
| 0.035 | 30 s | 900 s | F drain, budgeter + move all | +8.7 ± 2.6 | 0/20 | 0/20 | 14 | 0.1 |
| 0.035 | 120 s | 300 s | A no drain | +0.0 ± 0.0 | 0/20 | 1/20 | 0 | 0.0 |
| 0.035 | 120 s | 300 s | B drain, move nothing | +19.9 ± 9.3 | 9/20 | 10/20 | 0 | 0.0 |
| 0.035 | 120 s | 300 s | C drain, move 25% (recent first) | +19.7 ± 9.3 | 9/20 | 10/20 | 1 | 0.0 |
| 0.035 | 120 s | 300 s | D drain, move all that fits in notice (recent first) | +23.3 ± 8.9 | 11/20 | 12/20 | 10 | 0.2 |
| 0.035 | 120 s | 300 s | D' drain, move only into free space | +23.3 ± 8.9 | 11/20 | 12/20 | 9 | 0.0 |
| 0.035 | 120 s | 300 s | E drain, budgeter, move nothing | +0.5 ± 0.4 | 0/20 | 0/20 | 0 | 0.0 |
| 0.035 | 120 s | 300 s | F drain, budgeter + move all | +0.4 ± 0.4 | 0/20 | 0/20 | 10 | 0.2 |
| 0.035 | 120 s | 900 s | A no drain | +0.0 ± 0.0 | 0/20 | 1/20 | 0 | 0.0 |
| 0.035 | 120 s | 900 s | B drain, move nothing | +39.2 ± 6.3 | 18/20 | 2/20 | 0 | 0.0 |
| 0.035 | 120 s | 900 s | C drain, move 25% (recent first) | +39.4 ± 6.3 | 18/20 | 2/20 | 1 | 0.0 |
| 0.035 | 120 s | 900 s | D drain, move all that fits in notice (recent first) | +39.2 ± 6.4 | 18/20 | 2/20 | 10 | 0.2 |
| 0.035 | 120 s | 900 s | D' drain, move only into free space | +39.2 ± 6.4 | 18/20 | 2/20 | 9 | 0.0 |
| 0.035 | 120 s | 900 s | E drain, budgeter, move nothing | +7.8 ± 2.5 | 0/20 | 0/20 | 0 | 0.0 |
| 0.035 | 120 s | 900 s | F drain, budgeter + move all | +7.8 ± 2.3 | 0/20 | 0/20 | 10 | 0.2 |

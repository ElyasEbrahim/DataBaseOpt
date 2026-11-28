# Reproduction compared with the report

- Report: `results/experiments/main/final-session`, 2026-11-24 19:29 to 2026-11-25 02:43 (UTC+8).
- Reproduction: `results/experiments/main/repeat-session`, 2026-11-27 19:07 to 2026-11-28 02:14 (UTC+8).

Absolute times depend on the machine, so this compares relative results. As in the report, differences under 5% count as noise.

## The report's findings

| Finding | Report | Reproduction | Holds again |
| --- | --- | --- | --- |
| On TPC-H SF10, feedback finishes the workload more than 5% faster than greedy in every run at every budget | yes: 9 of 9 runs, 10–23% faster | yes: 9 of 9 runs, 10–23% faster | yes |
| On JOB at the 25% and 50% budgets, feedback is more than 5% faster than greedy in every run | yes: 6 of 6 runs, 38–49% faster | yes: 6 of 6 runs, 38–51% faster | yes |
| On JOB at the 10% budget, feedback is more than 5% slower than greedy in every run | yes: 3 of 3 runs, 7% slower | yes: 3 of 3 runs, 7% slower | yes |
| On JOB at the 25% and 50% budgets, feedback is not faster per query: no run's geometric mean is significantly lower (Wilcoxon p < 0.05) | yes: 0 of 6 runs significant, p = 0.21–0.56 | yes: 0 of 6 runs significant, p = 0.21–0.71 | yes |
| Every query returns the correct answer in every run | yes: 0 wrong answers in 34 runs | yes: 0 wrong answers in 34 runs | yes |

**5 of 5 findings hold in the reproduction, as in the report.**

## TPC-H SF10: workload time

Seconds to run the whole workload once, and the change against greedy at the same budget. A query that timed out counts at the time limit.

| Configuration | Report | vs greedy | Reproduction | vs greedy | Same result |
| --- | ---: | ---: | ---: | ---: | --- |
| no new indexes | 700.1 |  | 698.3 |  |  |
| greedy at 10% | 95.8 |  | 95.6 |  |  |
| sized at 10% | 94.8 | 1.1% faster | 93.3 | 2.3% faster | yes |
| feedback at 10%, run 1 | 75.4 | 21.3% faster | 74.2 | 22.4% faster | yes |
| feedback at 10%, run 2 | 74.1 | 22.7% faster | 73.8 | 22.7% faster | yes |
| feedback at 10%, run 3 | 78.4 | 18.2% faster | 73.3 | 23.3% faster | yes |
| greedy at 25% | 88.8 |  | 88.3 |  |  |
| sized at 25% | 81.9 | 7.8% faster | 82.8 | 6.1% faster | yes |
| feedback at 25%, run 1 | 68.7 | 22.7% faster | 69.4 | 21.4% faster | yes |
| feedback at 25%, run 2 | 72.0 | 18.9% faster | 71.7 | 18.7% faster | yes |
| feedback at 25%, run 3 | 69.9 | 21.2% faster | 72.0 | 18.4% faster | yes |
| greedy at 50% | 87.1 |  | 82.8 |  |  |
| sized at 50% | 84.1 | 3.4% faster | 82.8 | 0.1% faster | yes |
| feedback at 50%, run 1 | 76.4 | 12.3% faster | 72.0 | 13.0% faster | yes |
| feedback at 50%, run 2 | 68.8 | 21.0% faster | 71.9 | 13.2% faster | yes |
| feedback at 50%, run 3 | 78.6 | 9.8% faster | 74.3 | 10.3% faster | yes |

12 of 12 comparisons with greedy fall on the same side of the 5% noise level.

## JOB: workload time

Seconds to run the whole workload once, and the change against greedy at the same budget. A query that timed out counts at the time limit.

| Configuration | Report | vs greedy | Reproduction | vs greedy | Same result |
| --- | ---: | ---: | ---: | ---: | --- |
| no new indexes | 100.2 |  | 100.5 |  |  |
| greedy at 10% | 46.8 |  | 47.0 |  |  |
| sized at 10% | 44.0 | 6.0% faster | 43.9 | 6.6% faster | yes |
| feedback at 10%, run 1 | 50.1 | 7.1% slower | 50.3 | 7.1% slower | yes |
| feedback at 10%, run 2 | 50.0 | 6.7% slower | 50.0 | 6.6% slower | yes |
| feedback at 10%, run 3 | 50.2 | 7.2% slower | 50.2 | 6.9% slower | yes |
| greedy at 25% | 80.5 |  | 80.8 |  |  |
| sized at 25% | 80.9 | 0.5% slower | 81.2 | 0.4% slower | yes |
| feedback at 25%, run 1 | 50.1 | 37.8% faster | 50.0 | 38.2% faster | yes |
| feedback at 25%, run 2 | 49.7 | 38.2% faster | 50.0 | 38.2% faster | yes |
| feedback at 25%, run 3 | 41.3 | 48.7% faster | 50.1 | 38.0% faster | yes |
| greedy at 50% | 75.1 |  | 75.0 |  |  |
| sized at 50% | 75.1 | 0.1% faster | 75.3 | 0.3% slower | yes |
| feedback at 50%, run 1 | 42.1 | 43.9% faster | 42.2 | 43.8% faster | yes |
| feedback at 50%, run 2 | 42.3 | 43.7% faster | 42.4 | 43.5% faster | yes |
| feedback at 50%, run 3 | 42.1 | 44.0% faster | 36.8 | 50.9% faster | yes |

12 of 12 comparisons with greedy fall on the same side of the 5% noise level.

## Costs

Ranges over every budget and run.

| Database | Method | Index storage (GB), report | reproduction | Recommendation (s), report | reproduction | Build (s), report | reproduction |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TPC-H SF10 | greedy | 0.47–2.83 | 0.47–2.83 | 3–4 | 3–6 | 8.0–37.5 | 8.0–37.8 |
| TPC-H SF10 | sized | 0.59–2.83 | 0.59–2.83 | 12–55 | 13–58 | 9.8–37.7 | 9.7–38.0 |
| TPC-H SF10 | feedback | 0.42–1.76 | 0.42–1.76 | 605–902 | 612–886 | 6.9–12.8 | 7.1–11.4 |
| JOB | greedy | 0.36–1.35 | 0.36–1.35 | 59–155 | 60–155 | 2.7–12.7 | 2.7–12.7 |
| JOB | sized | 0.50–1.62 | 0.50–1.62 | 99–234 | 99–234 | 4.0–15.5 | 4.0–15.4 |
| JOB | feedback | 0.35–1.23 | 0.35–1.23 | 480–805 | 479–804 | 2.9–12.8 | 2.8–12.6 |

## Timing stability

| Database | Stable runs, report | reproduction | Baseline drift, report | reproduction |
| --- | ---: | ---: | ---: | ---: |
| TPC-H SF10 | 12 of 17 | 15 of 17 | -5.9% | -4.8% |
| JOB | 17 of 17 | 16 of 17 | -2.5% | +0.6% |

A run is stable when its three measured repeats differ by at most 5% of their median. The drift is how much the second no-index baseline differs from the first.

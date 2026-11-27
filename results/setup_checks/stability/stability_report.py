"""Applies the stability rule, which was fixed before measuring.

Repeat 1 is a warm-up. A workload passes if its four remaining totals differ by at
most 5% of their median, every query finishes, and every result is correct.
"""
import csv
import glob
import json
import statistics

LIMIT = 0.05
REPEATS = 5
WORKLOADS = ("tpch_sf10", "job", "tpch_sf30")


def spread(values):
    return (max(values) - min(values)) / statistics.median(values)


for db in WORKLOADS:
    paths = sorted(glob.glob(f"results/setup_checks/stability/*_{db}_stability/queries.csv"))
    if not paths:
        print(json.dumps({"db": db, "passed": False, "problem": "no results"}))
        continue
    with open(paths[-1], newline="") as handle:
        rows = list(csv.DictReader(handle))
    repeats = sorted({int(r["repeat"]) for r in rows})
    queries = sorted({r["query"] for r in rows})
    seconds = {(int(r["repeat"]), r["query"]): float(r["seconds"]) for r in rows if r["status"] == "ok"}
    complete = [q for q in queries if all((n, q) in seconds for n in repeats)]
    unfinished = sorted(set(queries) - set(complete))
    wrong = sorted({r["query"] for r in rows if r["matches_reference"] == "False"})
    if len(repeats) != REPEATS or not complete:
        print(json.dumps({"db": db, "passed": False, "problem": "incomplete run", "repeats": repeats}))
        continue

    totals = [sum(seconds[(n, q)] for q in complete) for n in repeats]
    warm = totals[1:]
    warm_spread = spread(warm)

    def warm_range(query):
        values = [seconds[(n, query)] for n in repeats[1:]]
        return max(values) - min(values)

    noisiest = sorted(complete, key=warm_range, reverse=True)[:3]
    print(
        json.dumps(
            {
                "db": db,
                "folder": paths[-1].split("/")[-2],
                "queries_in_totals": len(complete),
                "unfinished": unfinished,
                "wrong_results": wrong,
                "totals_seconds": [round(t, 1) for t in totals],
                "warmup_vs_warm_median": round(totals[0] / statistics.median(warm), 3),
                "warm_spread_percent": round(100 * warm_spread, 2),
                "spread_with_warmup_percent": round(100 * spread(totals), 2),
                "noisiest_warm_queries": [
                    f"{q} {min(seconds[(n, q)] for n in repeats[1:]):.2f}-{max(seconds[(n, q)] for n in repeats[1:]):.2f}s"
                    for q in noisiest
                ],
                "passed": warm_spread <= LIMIT and not unfinished and not wrong,
            }
        ),
        flush=True,
    )

"""Statistics for comparing two timed configurations, using only the standard library.

Each configuration was timed with three measured repeats of the whole workload. Two kinds of
uncertainty are reported for the ratio of workload times (method B over method A):
- measurement noise: resample each query's three repeat times, take the median, and sum;
- query mix: resample the queries themselves, which shows how much the result depends on a
  few queries.
A Wilcoxon signed-rank test on per-query log time ratios asks whether B makes individual
queries faster, giving every query equal weight regardless of its length.
"""
from __future__ import annotations

import csv
import json
import math
import random
import statistics
from pathlib import Path

TIMEOUT = 300.0


def repeats(folder: Path) -> dict[str, list[float]]:
    """Measured repeat times per query. A query that timed out counts at the limit."""
    out: dict[str, list[float]] = {}
    with (folder / "queries.csv").open(newline="") as handle:
        for row in csv.DictReader(handle):
            if row["phase"] == "measured":
                out.setdefault(row["query"], []).append(float(row["seconds"]) if row["status"] == "ok" else TIMEOUT)
    with (folder / "summary.csv").open(newline="") as handle:
        for row in csv.DictReader(handle):
            if row["status"] != "ok" or row["query"] not in out:
                out[row["query"]] = [TIMEOUT] * 3
    return out


def percentile_interval(values: list[float], level: float = 0.95) -> tuple[float, float]:
    ordered = sorted(values)
    low = ordered[int((1 - level) / 2 * (len(ordered) - 1))]
    high = ordered[int((1 + level) / 2 * (len(ordered) - 1))]
    return low, high


def wilcoxon(differences: list[float]) -> tuple[float, float, int]:
    """Two-sided signed-rank test, normal approximation with a tie correction. Zeros are dropped."""
    d = [x for x in differences if abs(x) > 1e-12]
    n = len(d)
    if n == 0:
        return 0.0, 1.0, 0
    order = sorted(range(n), key=lambda i: abs(d[i]))
    ranks = [0.0] * n
    ties = 0.0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(d[order[j + 1]]) == abs(d[order[i]]):
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        t = j - i + 1
        ties += t**3 - t
        i = j + 1
    w_plus = sum(rank for rank, x in zip(ranks, d) if x > 0)
    mean = n * (n + 1) / 4
    variance = n * (n + 1) * (2 * n + 1) / 24 - ties / 48
    z = (w_plus - mean) / math.sqrt(variance)
    return z, math.erfc(abs(z) / math.sqrt(2)), n


def compare(folder_a: Path, folder_b: Path, seed: str, rounds: int = 4000) -> dict:
    """Compare configuration B against configuration A on the queries both ran."""
    ra, rb = repeats(folder_a), repeats(folder_b)
    queries = sorted(set(ra) & set(rb))
    ma = {q: statistics.median(ra[q]) for q in queries}
    mb = {q: statistics.median(rb[q]) for q in queries}
    total_a, total_b = sum(ma.values()), sum(mb.values())
    logs = {q: math.log(mb[q] / ma[q]) for q in queries}
    rng = random.Random(seed)

    noise = []
    for _ in range(rounds):
        ta = sum(statistics.median(rng.choices(ra[q], k=len(ra[q]))) for q in queries)
        tb = sum(statistics.median(rng.choices(rb[q], k=len(rb[q]))) for q in queries)
        noise.append(tb / ta)
    mix, geo = [], []
    for _ in range(rounds):
        sample = rng.choices(queries, k=len(queries))
        mix.append(sum(mb[q] for q in sample) / sum(ma[q] for q in sample))
        geo.append(math.exp(sum(logs[q] for q in sample) / len(sample)))

    z, p, n = wilcoxon(list(logs.values()))
    totals_a = json.loads((folder_a / "summary.json").read_text())["repeat_totals_seconds"]
    totals_b = json.loads((folder_b / "summary.json").read_text())["repeat_totals_seconds"]
    return {
        "queries": len(queries),
        "total_a": round(total_a, 2),
        "total_b": round(total_b, 2),
        "ratio": total_b / total_a,
        "noise_interval": percentile_interval(noise),
        "mix_interval": percentile_interval(mix),
        "geomean_ratio": math.exp(sum(logs.values()) / len(queries)),
        "geomean_interval": percentile_interval(geo),
        "wilcoxon_z": z,
        "wilcoxon_p": p,
        "wilcoxon_n": n,
        "faster": sum(mb[q] <= 0.9 * ma[q] and ma[q] - mb[q] >= 0.1 for q in queries),
        "slower": sum(mb[q] >= 1.1 * ma[q] and mb[q] - ma[q] >= 0.1 for q in queries),
        "every_repeat_faster": max(totals_b) < min(totals_a),
        "every_repeat_slower": min(totals_b) > max(totals_a),
    }

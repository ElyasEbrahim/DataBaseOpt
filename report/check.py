"""Check that every number in the report follows from the raw measurements shipped with it.

Run from the project root:  python3 report/check.py   (or ./reproduce check)
It needs Python 3.9 or later and nothing else, and it changes no file. For the final session
and its repeat, it checks that
1. every run's summary.csv and summary.json agree with queries.csv, the log of every query
   execution they were computed from, the same way dbopt/runner.py computes them;
2. every execution's answer matched its reference, apart from queries that timed out; and
3. recomputing report/data.json from those runs gives the same numbers.
"""
from __future__ import annotations

import csv
import json
import math
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from collect import REPEAT, SESSION, report_data  # noqa: E402

ROOT = HERE.parent
STABILITY_LIMIT_PERCENT = 5.0  # as in dbopt/runner.py


def flag(text: str) -> bool | None:
    return None if text == "" else text == "True"


def number(text: str) -> float | None:
    return None if text == "" else float(text)


def executions(folder: Path) -> list[dict]:
    with (folder / "queries.csv").open(newline="") as handle:
        return [
            {
                "repeat": int(row["repeat"]),
                "phase": row["phase"],
                "query": row["query"],
                "status": row["status"],
                "seconds": float(row["seconds"]),
                "rows": None if row["rows"] == "" else int(row["rows"]),
                "digest": row["digest"] or None,
                "matches_reference": flag(row["matches_reference"]),
                "matches_answer": flag(row["matches_answer"]),
            }
            for row in csv.DictReader(handle)
        ]


def summarize_query(records: list[dict]) -> dict:
    """dbopt/runner.py's _summarize_query."""
    ok = [r for r in records if r["status"] == "ok"]
    statuses = {r["status"] for r in records}
    status = "error" if "error" in statuses else "timeout" if "timeout" in statuses else "ok"
    checks = [r[f] for r in ok for f in ("matches_reference", "matches_answer") if r[f] is not None]
    if False in checks or len({r["digest"] for r in ok}) > 1:
        correctness = "mismatch"
    elif checks:
        correctness = "verified"
    else:
        correctness = "unchecked"
    times = [r["seconds"] for r in ok if r["phase"] == "measured"]
    return {
        "status": status,
        "median_seconds": round(statistics.median(times), 4) if times else None,
        "min_seconds": round(min(times), 4) if times else None,
        "max_seconds": round(max(times), 4) if times else None,
        "rows": ok[0]["rows"] if ok else None,
        "correctness": correctness if ok else "not_run",
    }


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(pct / 100 * len(ordered)) - 1, 0)]


def same(a: object, b: object, tolerance: float) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(a - b) <= tolerance
    return a == b


def check_run(folder: Path, problems: list[str]) -> list[dict]:
    """Recompute one run's summaries from its executions and note every disagreement."""
    records = executions(folder)
    names = list(dict.fromkeys(r["query"] for r in records))
    per_query = {name: summarize_query([r for r in records if r["query"] == name]) for name in names}
    where = folder.relative_to(ROOT) if folder.is_relative_to(ROOT) else folder

    with (folder / "summary.csv").open(newline="") as handle:
        written = {row["query"]: row for row in csv.DictReader(handle)}
    if set(written) != set(per_query):
        problems.append(f"{where}: summary.csv lists other queries than queries.csv")
    for name, expected in per_query.items():
        row = written.get(name, {})
        for field in ("median_seconds", "min_seconds", "max_seconds"):
            if not same(number(row.get(field, "")), expected[field], 1e-9):
                problems.append(f"{where}: {name} {field} is {row.get(field)}, but the executions give {expected[field]}")
        for field in ("status", "correctness"):
            if row.get(field) != expected[field]:
                problems.append(f"{where}: {name} {field} is {row.get(field)}, but the executions give {expected[field]}")
        if not same(number(row.get("rows", "")), expected["rows"], 0):
            problems.append(f"{where}: {name} rows is {row.get('rows')}, but the executions give {expected['rows']}")

    # dbopt/runner.py's _repeat_totals and _spread_percent. It summed a set, so the last
    # rounded digit can differ.
    measured = [r for r in records if r["phase"] == "measured"]
    repeats = sorted({r["repeat"] for r in measured})
    seconds = {(r["repeat"], r["query"]): r["seconds"] for r in measured if r["status"] == "ok"}
    complete = {r["query"] for r in measured if all((n, r["query"]) in seconds for n in repeats)}
    totals = [round(sum(seconds[(n, q)] for q in sorted(complete)), 3) for n in repeats]
    spread = None
    if len(totals) >= 2 and statistics.median(totals) != 0:
        spread = round(100 * (max(totals) - min(totals)) / statistics.median(totals), 2)
    completed = [name for name in names if per_query[name]["status"] == "ok"]
    times = [per_query[name]["median_seconds"] for name in completed]
    expected = {
        "repeat_totals_seconds": totals,
        "repeat_spread_percent": spread,
        "stable": None if spread is None else spread <= STABILITY_LIMIT_PERCENT,
        "queries": len(names),
        "completed": len(completed),
        "timed_out": [n for n in names if per_query[n]["status"] == "timeout"],
        "errors": [n for n in names if per_query[n]["status"] == "error"],
        "workload_seconds_completed_queries": round(sum(times), 3),
        "p50_seconds": percentile(times, 50),
        "p95_seconds": percentile(times, 95),
        "result_mismatches": [n for n in names if per_query[n]["correctness"] == "mismatch"],
        "results_verified": sum(per_query[n]["correctness"] == "verified" for n in names),
        "results_unchecked": [n for n in names if per_query[n]["correctness"] == "unchecked"],
    }
    summary = json.loads((folder / "summary.json").read_text())
    for field, value in expected.items():
        written_value = summary.get(field)
        if field == "repeat_totals_seconds":
            agree = len(written_value) == len(value) and all(same(a, b, 0.0015) for a, b in zip(written_value, value))
        elif field == "stable" and spread is not None and abs(spread - STABILITY_LIMIT_PERCENT) < 0.02:
            agree = True  # the rounding above can move a spread this close to the limit
        else:
            tolerance = {"repeat_spread_percent": 0.011, "workload_seconds_completed_queries": 0.0015}.get(field, 1e-9)
            agree = same(written_value, value, tolerance)
        if not agree:
            problems.append(f"{where}: summary.json {field} is {written_value}, but the executions give {value}")
    return records


def compare_values(a: object, b: object, path: str, problems: list[str], counter: list[int]) -> None:
    """Compare two JSON values, allowing floating-point rounding in the last digits."""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            problems.append(f"{path}: keys differ: {sorted(set(a) ^ set(b))}")
        for key in sorted(set(a) & set(b)):
            compare_values(a[key], b[key], f"{path}.{key}", problems, counter)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            problems.append(f"{path}: {len(a)} items instead of {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            compare_values(x, y, f"{path}[{i}]", problems, counter)
    else:
        counter[0] += 1
        # Whole numbers must match exactly. Other numbers may differ in their last digits,
        # because log and exp, and since Python 3.12 sum, round differently across platforms.
        floats = any(type(v) is float for v in (a, b)) and all(type(v) in (int, float) for v in (a, b))
        if floats and not math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-15):
            problems.append(f"{path}: recomputed {a}, shipped {b}")
        elif not floats and (a != b or type(a) is not type(b)):
            problems.append(f"{path}: recomputed {a!r}, shipped {b!r}")


def main() -> int:
    problems: list[str] = []
    sessions = [path for path in (SESSION, REPEAT) if path.exists()]
    folders = sorted(path.parent for session in sessions for path in session.rglob("queries.csv"))
    total = ok = checked = wrong = timeouts = 0
    for folder in folders:
        for record in check_run(folder, problems):
            total += 1
            timeouts += record["status"] == "timeout"
            if record["status"] == "ok":
                ok += 1
                flags = [record[f] for f in ("matches_reference", "matches_answer") if record[f] is not None]
                checked += bool(flags)
                wrong += False in flags
    unchecked = ok - checked
    shown = ", ".join(str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path) for path in sessions)
    print(f"Run summaries: {len(folders)} runs and {total:,} query executions in {shown}.")
    print(f"Answers: {checked:,} of {ok:,} finished executions compared with a reference, {wrong} wrong; {timeouts} timed out.")
    if unchecked or wrong:
        problems.append(f"{unchecked} finished executions had no reference and {wrong} returned a wrong answer")

    counter = [0]
    shipped = json.loads((HERE / "data.json").read_text())
    recomputed = json.loads(json.dumps(report_data()))  # as written to the file, so tuples become lists
    compare_values(recomputed, shipped, "data.json", problems, counter)
    print(f"Report data: recomputed {counter[0]:,} values of report/data.json from those runs.")

    if problems:
        print(f"\nCheck FAILED with {len(problems)} differences:")
        for problem in problems[:40]:
            print(f"  {problem}")
        if len(problems) > 40:
            print(f"  ... and {len(problems) - 40} more")
        return 1
    print("\nCheck passed: every summary agrees with its execution log, every finished query returned its reference")
    print("answer, and every number in report/data.json, which the reports print, follows from the raw results.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

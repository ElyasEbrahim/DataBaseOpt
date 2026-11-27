"""Run a query workload with timeouts, repeats, and result verification."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import statistics
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import sql

from . import tpch
from .common import BENCHMARKS, RESULTS, connect
from .indexes import list_indexes

SETTINGS = (
    "shared_buffers",
    "effective_cache_size",
    "work_mem",
    "hash_mem_multiplier",
    "maintenance_work_mem",
    "max_parallel_workers",
    "max_parallel_workers_per_gather",
    "random_page_cost",
    "effective_io_concurrency",
    "jit",
    "autovacuum",
    "wal_level",
)
FIELDS = ("repeat", "phase", "query", "status", "seconds", "rows", "digest", "matches_reference", "matches_answer", "error")
SUMMARY_FIELDS = ("query", "status", "median_seconds", "min_seconds", "max_seconds", "rows", "correctness")
# Measured repeats should not differ by more than this share of their median.
STABILITY_LIMIT_PERCENT = 5.0


@dataclass(frozen=True)
class Query:
    name: str
    text: str


def _job_order(path: Path) -> tuple[int, str]:
    match = re.fullmatch(r"(\d+)([a-z])", path.stem)
    return int(match[1]), match[2]


def load_workload(dbname: str, only: set[str] | None = None) -> list[Query]:
    if dbname.startswith("tpch_sf"):
        sf = int(dbname.removeprefix("tpch_sf"))
        queries = [Query(f"q{p.stem}", tpch.query_text(p, sf)) for p in sorted(tpch.QUERIES.glob("*.sql"))]
    elif dbname == "job":
        paths = sorted((BENCHMARKS / "job" / "queries").glob("*.sql"), key=_job_order)
        queries = [Query(p.stem, p.read_text()) for p in paths]
    else:
        raise SystemExit(f"No workload is defined for {dbname}.")
    if only:
        unknown = only - {q.name for q in queries}
        if unknown:
            raise SystemExit(f"Unknown queries: {sorted(unknown)}")
        queries = [q for q in queries if q.name in only]
    return queries


def environment(conn) -> dict:
    settings = dict(
        conn.execute("SELECT name, current_setting(name) FROM pg_settings WHERE name = ANY(%s)", [list(SETTINGS)]).fetchall()
    )
    read = "SELECT trim(both E'\\n' from pg_read_file(%s))"
    return {
        "postgres": conn.execute("SHOW server_version").fetchone()[0],
        "hypopg": conn.execute("SELECT default_version FROM pg_available_extensions WHERE name = 'hypopg'").fetchone()[0],
        "memory_limit_bytes": int(conn.execute(read, ["/sys/fs/cgroup/memory.max"]).fetchone()[0]),
        "cpus": conn.execute(read, ["/sys/fs/cgroup/cpuset.cpus.effective"]).fetchone()[0],
        "settings": settings,
    }


def _canonical(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (Decimal, float)):
        return f"{Decimal(str(value)):.4f}"
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value).rstrip()


def result_digest(rows: list[tuple]) -> str:
    """Hash a result independently of row order, so ties in ORDER BY do not differ."""
    digest = hashlib.sha256()
    for line in sorted("|".join(_canonical(v) for v in row) for row in rows):
        digest.update(line.encode())
        digest.update(b"\n")
    return digest.hexdigest()[:16]


def _connect_when_ready(dbname: str) -> psycopg.Connection:
    for _ in range(30):
        try:
            return connect(dbname)
        except psycopg.OperationalError:
            time.sleep(2)
    return connect(dbname)


def _execute(dbname: str, query: Query, timeout_s: int) -> tuple[str, float, list | None, str]:
    conn = _connect_when_ready(dbname)
    try:
        conn.execute("SET default_transaction_read_only = on")
        conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(timeout_s * 1000)))
        started = time.perf_counter()
        try:
            rows = conn.execute(query.text).fetchall()
        except psycopg.errors.QueryCanceled:
            return "timeout", time.perf_counter() - started, None, ""
        except psycopg.Error as exc:
            return "error", time.perf_counter() - started, None, str(exc).splitlines()[0]
        return "ok", time.perf_counter() - started, rows, ""
    finally:
        conn.close()


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(pct / 100 * len(ordered)) - 1, 0)]


def _summarize_query(name: str, records: list[dict]) -> dict:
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
    # Warm-up results are still checked, but their times are not reported.
    times = [r["seconds"] for r in ok if r["phase"] == "measured"]
    return {
        "query": name,
        "status": status,
        "median_seconds": round(statistics.median(times), 4) if times else None,
        "min_seconds": round(min(times), 4) if times else None,
        "max_seconds": round(max(times), 4) if times else None,
        "rows": ok[0]["rows"] if ok else None,
        "correctness": correctness if ok else "not_run",
    }


def _repeat_totals(records: list[dict]) -> list[float]:
    """Total each measured repeat over the queries that finished in all of them."""
    measured = [r for r in records if r["phase"] == "measured"]
    repeats = sorted({r["repeat"] for r in measured})
    seconds = {(r["repeat"], r["query"]): r["seconds"] for r in measured if r["status"] == "ok"}
    complete = {r["query"] for r in measured if all((n, r["query"]) in seconds for n in repeats)}
    return [round(sum(seconds[(n, q)] for q in complete), 3) for n in repeats]


def _spread_percent(totals: list[float]) -> float | None:
    if len(totals) < 2 or statistics.median(totals) == 0:
        return None
    return round(100 * (max(totals) - min(totals)) / statistics.median(totals), 2)


def run(
    dbname: str,
    label: str,
    repeat: int,
    timeout_s: int,
    only: set[str] | None = None,
    save_reference: bool = False,
    warmup: int = 1,
) -> int:
    return run_workload(dbname, label, repeat, timeout_s, only, save_reference, warmup)[0]


def run_workload(
    dbname: str,
    label: str,
    repeat: int,
    timeout_s: int,
    only: set[str] | None = None,
    save_reference: bool = False,
    warmup: int = 1,
) -> tuple[int, Path]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", label):
        raise SystemExit("Labels may only use letters, digits, '_', '-', and '.'.")
    if repeat < 1 or warmup < 0:
        raise SystemExit("Use at least one measured repeat and a warm-up count of zero or more.")
    queries = load_workload(dbname, only)
    reference_path = BENCHMARKS / "reference" / f"{dbname}.json"
    reference = json.loads(reference_path.read_text()) if reference_path.exists() else {}
    with connect(dbname) as conn:
        env = environment(conn)
        indexes = list_indexes(conn)
    started_at = datetime.now()
    out = RESULTS / f"{started_at:%Y%m%d-%H%M%S}_{dbname}_{label}"
    out.mkdir(parents=True)
    meta = {
        "database": dbname,
        "label": label,
        "repeat": repeat,
        "warmup_repeats": warmup,
        "timeout_seconds": timeout_s,
        "started_at": started_at.isoformat(timespec="seconds"),
        "environment": env,
        "indexes": indexes,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    records: list[dict] = []
    stopped: set[str] = set()
    with (out / "queries.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        passes = warmup + repeat
        for attempt in range(1, passes + 1):
            phase = "warmup" if attempt <= warmup else "measured"
            for query in queries:
                if query.name in stopped:
                    continue
                status, seconds, rows, error = _execute(dbname, query, timeout_s)
                record = {
                    "repeat": attempt,
                    "phase": phase,
                    "query": query.name,
                    "status": status,
                    "seconds": round(seconds, 4),
                    "rows": len(rows) if rows is not None else None,
                    "digest": None,
                    "matches_reference": None,
                    "matches_answer": None,
                    "error": error,
                }
                if rows is not None:
                    record["digest"] = result_digest(rows)
                    if query.name in reference:
                        record["matches_reference"] = record["digest"] == reference[query.name]
                    if dbname == "tpch_sf1":
                        record["matches_answer"] = tpch.answer_matches(query.name, rows)
                else:
                    # A query that timed out or failed is not retried in later repeats.
                    stopped.add(query.name)
                records.append(record)
                writer.writerow(record)
                handle.flush()
                print(f"  [{attempt}/{passes} {phase}] {query.name}: {status} {seconds:.2f}s", flush=True)

    per_query = [_summarize_query(q.name, [r for r in records if r["query"] == q.name]) for q in queries]
    with (out / "summary.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(per_query)

    completed = [q for q in per_query if q["status"] == "ok"]
    times = [q["median_seconds"] for q in completed]
    totals = _repeat_totals(records)
    spread = _spread_percent(totals)
    summary = {
        "database": dbname,
        "label": label,
        "warmup_repeats": warmup,
        "measured_repeats": repeat,
        "repeat_totals_seconds": totals,
        "repeat_spread_percent": spread,
        "stable": None if spread is None else spread <= STABILITY_LIMIT_PERCENT,
        "queries": len(queries),
        "completed": len(completed),
        "timed_out": [q["query"] for q in per_query if q["status"] == "timeout"],
        "errors": [q["query"] for q in per_query if q["status"] == "error"],
        "workload_seconds_completed_queries": round(sum(times), 3),
        "p50_seconds": _percentile(times, 50),
        "p95_seconds": _percentile(times, 95),
        "result_mismatches": [q["query"] for q in per_query if q["correctness"] == "mismatch"],
        "results_verified": sum(q["correctness"] == "verified" for q in per_query),
        "results_unchecked": [q["query"] for q in per_query if q["correctness"] == "unchecked"],
        "added_index_bytes": sum(i["bytes"] for i in indexes if not i["constraint"]),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    if save_reference:
        _save_reference(reference_path, reference, per_query, records, summary)

    print(json.dumps(summary, indent=2))
    if summary["stable"] is False:
        print(f"Warning: measured repeats differ by {spread}% of their median, above the {STABILITY_LIMIT_PERCENT:g}% limit.")
    print(f"Results: {out.relative_to(RESULTS.parent)}")
    return (1 if summary["result_mismatches"] or summary["errors"] else 0), out


def _save_reference(path: Path, reference: dict, per_query: list, records: list, summary: dict) -> None:
    if summary["result_mismatches"] or summary["errors"]:
        raise SystemExit("Not saving reference results because this run has mismatches or errors.")
    merged = dict(reference)
    for item in per_query:
        if item["status"] == "ok":
            merged[item["query"]] = next(r["digest"] for r in records if r["query"] == item["query"] and r["status"] == "ok")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(merged.items())), indent=2) + "\n")
    print(f"Saved {len(merged)} reference digests to {path.relative_to(BENCHMARKS.parent)}", flush=True)


def _read_run(name: str) -> tuple[dict, dict]:
    path = Path(name) if Path(name).is_absolute() else RESULTS / Path(name).name
    summary = json.loads((path / "summary.json").read_text())
    with (path / "summary.csv").open() as handle:
        return summary, {row["query"]: row for row in csv.DictReader(handle)}


def compare(baseline: str, candidate: str) -> int:
    base_summary, base = _read_run(baseline)
    cand_summary, cand = _read_run(candidate)
    shared = [q for q in base if q in cand and base[q]["status"] == "ok" and cand[q]["status"] == "ok"]
    base_total = sum(float(base[q]["median_seconds"]) for q in shared)
    cand_total = sum(float(cand[q]["median_seconds"]) for q in shared)
    print(f"Queries completed in both runs: {len(shared)} of {len(base)}")
    if cand_total > 0:
        print(f"Workload time on those queries: {base_total:.2f}s -> {cand_total:.2f}s ({base_total / cand_total:.2f}x)")
    print(f"Timed out in baseline only: {sorted(set(base_summary['timed_out']) - set(cand_summary['timed_out']))}")
    print(f"Timed out in candidate only: {sorted(set(cand_summary['timed_out']) - set(base_summary['timed_out']))}")
    print(f"Timed out in both: {sorted(set(base_summary['timed_out']) & set(cand_summary['timed_out']))}")
    print(f"Added index storage: {cand_summary['added_index_bytes'] / 1024**3:.3f} GB")
    mismatches = sorted(set(base_summary["result_mismatches"]) | set(cand_summary["result_mismatches"]))
    print(f"Result mismatches: {mismatches}")
    return 1 if mismatches else 0

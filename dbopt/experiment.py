"""Run every recommender at every storage budget and collect the results.

Progress is saved after each step, so rerunning the same command resumes the series.
Maintenance is measured on a throwaway copy, so it cannot change the tables or the
statistics that query timings depend on.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

from psycopg import sql

from . import indexes
from .candidates import held_out_names
from .common import ADMIN_DB, RESULTS, ROOT, connect, drop_database
from .recommend import recommend
from .refresh import refresh
from .runner import load_workload, run_workload

MEASURED_REPEATS = 3
MAINTENANCE_ROUNDS = 3
# A query counts as faster or slower than the baseline only past both limits.
CHANGE_RATIO = 1.2
CHANGE_SECONDS = 0.5
DRIFT_LIMIT_PERCENT = 5.0

# The second pass, fixed before any of its results were seen. Every budget where either
# method missed the stability limit is timed again for both methods, so each head-to-head
# comparison comes from one session. Its numbers replace the first pass in whichever
# direction they move, and each step is measured only once.
RETIME = {
    "job": ["greedy-b10", "feedback-b10", "greedy-b50", "feedback-b50"],
    "tpch_sf10": ["greedy-b25", "feedback-b25", "greedy-b50", "feedback-b50"],
}
# A status command ran during close keep-or-reject decisions in this recommendation.
REPEAT_RECOMMENDATION = {"job/feedback-b10"}
# The first pass measured this while other applications were slowing the Mac.
REPEAT_MAINTENANCE = {"job"}

# The third pass, fixed before any of its results were seen. It repeats only the work that
# ran while another application was open, chosen from run times rather than from the numbers.
# Its numbers replace the earlier ones in whichever direction they move.
THIRD_RETIME = {
    "job": ["greedy-b50", "feedback-b50"],
    "tpch_sf10": ["greedy-b25", "feedback-b25", "greedy-b50", "feedback-b50"],
}
# Antigravity was open during this first-pass recommendation, and Chrome and Claude started near its end.
THIRD_REPEAT_RECOMMENDATION = {"job/feedback-b50"}
THIRD_REPEAT_MAINTENANCE = {"job"}

# Every timing again in one session, fixed before any of its results were seen. The earlier
# passes overlapped other applications, and on 2026-11-24 the Mac ran JOB 9.4% faster than on
# 2026-11-23, so timings from different sessions cannot be combined. Each method keeps the
# indexes it already chose. Only this recommendation runs again, because other applications
# were open during it.
SESSION_REPEAT_RECOMMENDATION = {"job/feedback-b50"}


class Manifest:
    def __init__(self, path: Path, settings: dict):
        self.path = path
        self.steps: dict = json.loads(path.read_text()) if path.exists() else {"settings": settings}
        if self.steps["settings"] != settings:
            raise SystemExit(f"{path} was created with different settings: {self.steps['settings']}")

    def record(self, key: str, value: dict) -> None:
        self.steps[key] = value
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.steps, indent=2) + "\n")
        os.replace(temporary, self.path)


def _keep(folder: Path, destination: Path) -> str:
    destination.mkdir(parents=True, exist_ok=True)
    shutil.move(str(folder), destination / folder.name)
    return folder.name


def _measure(db: str, label: str, timeout: int, only: set[str] | None = None) -> Path:
    # Flush index builds first, so a checkpoint cannot land inside the timings.
    with connect(db) as conn:
        conn.execute("CHECKPOINT")
    code, folder = run_workload(db, label, MEASURED_REPEATS, timeout, only)
    if code:
        raise SystemExit(f"{db} {label} returned wrong results or errors. See {folder}.")
    return folder


def _baseline(root: Path, manifest: Manifest, db: str, name: str, timeout: int) -> None:
    key = f"{db}/{name}"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    indexes.reset(db)
    manifest.record(key, {"run": _keep(_measure(db, name, timeout), root / db)})


def _apply_within_budget(db: str, config: Path, budget: int) -> tuple[Path, list[str]]:
    """Build a configuration. If its real size is over budget, remove the last index."""
    trimmed: list[str] = []
    while True:
        folder = indexes.apply(db, config)
        if json.loads((folder / "build.json").read_text())["index_bytes"] <= budget:
            return folder, trimmed
        statements = indexes.read_statements(config)
        trimmed.append(statements[-1])
        shutil.rmtree(folder)
        comments = [line for line in config.read_text().splitlines() if line.startswith("--")]
        lines = [*comments, f"-- Removed to fit the budget: {statements[-1]}", *(f"{s};" for s in statements[:-1])]
        config.write_text("\n".join(lines) + "\n")


def _configuration(root: Path, manifest: Manifest, db: str, method: str, budget: float, timeout: int) -> None:
    label = f"{method}-b{budget:g}"
    key = f"{db}/{label}"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    indexes.reset(db)
    report = recommend(db, method, budget)
    recommended = _keep(RESULTS / report["folder"], root / db)
    config = root / db / f"{label}.sql"
    shutil.copy2(ROOT / report["config"], config)
    build, trimmed = _apply_within_budget(db, config, report["budget_bytes"])
    run = _measure(db, label, timeout)
    indexes.reset(db)
    manifest.record(
        key,
        {
            "recommend": recommended,
            "build": _keep(build, root / db),
            "run": _keep(run, root / db),
            "config": config.name,
            "trimmed_to_fit_budget": trimmed,
        },
    )


def _maintenance(root: Path, manifest: Manifest, db: str, budgets: list[float], methods: list[str]) -> None:
    key = f"{db}/maintenance"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    indexes.reset(db)
    copy = f"{db}_maint"
    drop_database(copy)
    with connect(ADMIN_DB) as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {} STRATEGY FILE_COPY").format(sql.Identifier(copy), sql.Identifier(db))
        )
    results = {}
    try:
        entries: list[tuple[str, Path | None]] = [("baseline", None)]
        entries += [
            (f"{method}-b{budget:g}", root / db / f"{method}-b{budget:g}.sql") for budget in budgets for method in methods
        ]
        for label, config in entries:
            indexes.reset(copy)
            if config is not None:
                shutil.rmtree(indexes.apply(copy, config))
            results[label] = _keep(refresh(copy, label, MAINTENANCE_ROUNDS), root / db)
    finally:
        drop_database(copy)
    manifest.record(key, results)


def _times(folder: Path, timeout: int) -> dict[str, float]:
    """Median time per query. A query that timed out counts at the time limit."""
    with (folder / "summary.csv").open(newline="") as handle:
        return {
            row["query"]: float(row["median_seconds"]) if row["status"] == "ok" else float(timeout)
            for row in csv.DictReader(handle)
        }


def _read(folder: Path, name: str) -> dict:
    return json.loads((folder / name).read_text())


def summarize(
    root: Path,
    manifest: Manifest | SimpleNamespace,
    databases: list[str],
    budgets: list[float],
    methods: list[str],
    timeout: int,
    output: Path | None = None,
) -> None:
    output = output or root
    rows: list[dict] = []
    drift: dict[str, float] = {}
    for db in databases:
        directory = root / db
        base_folder = directory / manifest.steps[f"{db}/baseline-start"]["run"]
        base = _times(base_folder, timeout)
        base_summary = _read(base_folder, "summary.json")
        end_folder = directory / manifest.steps[f"{db}/baseline-end"]["run"]
        end = _times(end_folder, timeout)
        unfinished = set(base_summary["timed_out"]) | set(_read(end_folder, "summary.json")["timed_out"])
        shared = [query for query in base if query not in unfinished]
        start_total = sum(base[query] for query in shared)
        drift[db] = round(100 * (sum(end[query] for query in shared) - start_total) / start_total, 2)
        finishers = [query for query in base if query not in base_summary["timed_out"]]
        held_out = held_out_names(load_workload(db)) if db == "job" else set()
        maintenance = manifest.steps[f"{db}/maintenance"]

        def row_for(method: str, budget: float, run: Path, label: str, step: dict | None) -> dict:
            times = _times(run, timeout)
            summary = _read(run, "summary.json")
            refresh_report = _read(directory / maintenance[label], "refresh.json")
            total = sum(times.values())
            faster = [q for q in times if base[q] >= times[q] * CHANGE_RATIO and base[q] - times[q] >= CHANGE_SECONDS]
            slower = [q for q in times if times[q] >= base[q] * CHANGE_RATIO and times[q] - base[q] >= CHANGE_SECONDS]
            row = {
                "database": db,
                "method": method,
                "budget_percent": budget,
                "workload_seconds": round(total, 2),
                "speedup": round(sum(base.values()) / total, 3),
                # The same total without queries the baseline could not finish, whose
                # time limit would otherwise dominate the speedup.
                "seconds_on_baseline_finishers": round(sum(times[q] for q in finishers), 2),
                "speedup_on_baseline_finishers": round(sum(base[q] for q in finishers) / sum(times[q] for q in finishers), 3),
                "timeouts": len(summary["timed_out"]),
                "faster_queries": len(faster),
                "slower_queries": len(slower),
                "added_seconds_on_slower": round(sum(times[q] - base[q] for q in slower), 2),
                "repeat_spread_percent": summary["repeat_spread_percent"],
                "stable": summary["stable"],
                "result_mismatches": len(summary["result_mismatches"]),
                "index_gb": round(summary["added_index_bytes"] / 1024**3, 3),
                "budget_used_percent": 0.0,
                "insert_seconds": refresh_report["median_insert_seconds"],
                "delete_seconds": refresh_report["median_delete_seconds"],
                "vacuum_seconds": refresh_report["median_vacuum_seconds"],
                "index_count": 0,
                "build_seconds": 0.0,
                "recommendation_seconds": 0.0,
                "whatif_plans": 0,
                "indexes_tested": 0,
                "trimmed_to_fit_budget": 0,
            }
            if db == "job":
                row["tuning_seconds"] = round(sum(v for q, v in times.items() if q not in held_out), 2)
                row["held_out_seconds"] = round(sum(v for q, v in times.items() if q in held_out), 2)
            if step:
                build = _read(directory / step["build"], "build.json")
                advice = _read(directory / step["recommend"], "recommend.json")
                row.update(
                    index_count=len(build["indexes"]),
                    budget_used_percent=round(100 * build["index_bytes"] / advice["budget_bytes"], 1),
                    build_seconds=build["build_seconds"],
                    recommendation_seconds=advice["recommendation_seconds"],
                    whatif_plans=advice["whatif_plans"],
                    indexes_tested=advice.get("trials", 0),
                    trimmed_to_fit_budget=len(step["trimmed_to_fit_budget"]),
                )
            return row

        rows.append(row_for("baseline", 0, base_folder, "baseline", None))
        for budget in budgets:
            for method in methods:
                label = f"{method}-b{budget:g}"
                step = manifest.steps[f"{db}/{label}"]
                rows.append(row_for(method, budget, directory / step["run"], label, step))

    fields = sorted({field for row in rows for field in row}, key=lambda name: list(rows[-1]).index(name) if name in rows[-1] else 99)
    with (output / "summary.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fields)
        writer.writeheader()
        writer.writerows(rows)
    report = {
        "timeout_seconds": timeout,
        "baseline_drift_percent": drift,
        "baseline_drift_within_limit": all(abs(value) <= DRIFT_LIMIT_PERCENT for value in drift.values()),
        "rows": rows,
    }
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"baseline_drift_percent": drift}))
    for row in rows:
        print(
            f"{row['database']:10} {row['method']:9} b{row['budget_percent']:<3g} "
            f"{row['workload_seconds']:9.1f}s  x{row['speedup']:<6} timeouts {row['timeouts']}  "
            f"slower {row['slower_queries']:<3} {row['index_gb']:.2f} GB  advice {row['recommendation_seconds']:.0f}s"
        )


def run_experiment(name: str, databases: list[str], budgets: list[float], methods: list[str], timeout: int) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise SystemExit("Experiment names may only use letters, digits, '_', '-', and '.'.")
    root = RESULTS / "experiments" / name
    root.mkdir(parents=True, exist_ok=True)
    settings = {"databases": databases, "budgets": budgets, "methods": methods, "timeout": timeout}
    manifest = Manifest(root / "manifest.json", settings)
    for db in databases:
        _baseline(root, manifest, db, "baseline-start", timeout)
        for budget in budgets:
            for method in methods:
                _configuration(root, manifest, db, method, budget, timeout)
        _baseline(root, manifest, db, "baseline-end", timeout)
        _maintenance(root, manifest, db, budgets, methods)
    summarize(root, manifest, databases, budgets, methods, timeout)
    print(f"Results: {root.relative_to(RESULTS.parent)}")


def _baseline_check(
    root: Path,
    manifest: Manifest,
    source_root: Path,
    source: dict,
    db: str,
    stop_if_different: bool,
    full_workload: bool = False,
) -> None:
    """Time the no-new-index workload again and compare it with the first baseline.

    With full_workload it runs exactly as the first baseline did, including queries that
    time out. The comparison still uses only the queries the first baseline finished.
    """
    key = f"{db}/baseline-check"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    timeout = source["settings"]["timeout"]
    indexes.reset(db)
    reference = source_root / db / source[f"{db}/baseline-start"]["run"]
    first = _times(reference, timeout)
    finishers = set(first) - set(_read(reference, "summary.json")["timed_out"])
    run = _measure(db, "baseline-check", timeout, None if full_workload else finishers)
    current = _times(run, timeout)
    change = round(100 * (sum(current[q] for q in finishers) / sum(first[q] for q in finishers) - 1), 2)
    folder = _keep(run, root / db)
    print(f"{key}: {change:+.2f}% against the first baseline", flush=True)
    if stop_if_different and abs(change) > DRIFT_LIMIT_PERCENT:
        if change > 0:
            raise SystemExit(
                f"{db} ran {change:.1f}% slower than its first baseline, so the Mac is too busy to measure. "
                "Close other applications and start this pass again."
            )
        raise SystemExit(
            f"{db} ran {-change:.1f}% faster than its first baseline, so this session's timings "
            "cannot be combined with the earlier passes."
        )
    manifest.record(key, {"run": folder, "change_percent": change})


def _retime(
    root: Path, manifest: Manifest, source_root: Path, source: dict, db: str, label: str, repeat_recommendation: set[str]
) -> None:
    key = f"{db}/{label}"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    directory = root / db
    directory.mkdir(parents=True, exist_ok=True)
    first = source[key]
    budget_bytes = _read(source_root / db / first["recommend"], "recommend.json")["budget_bytes"]
    config = directory / f"{label}.sql"
    entry: dict = {}
    indexes.reset(db)
    if key in repeat_recommendation:
        method, budget = label.rsplit("-b", 1)
        report = recommend(db, method, float(budget))
        entry["recommend"] = _keep(RESULTS / report["folder"], directory)
        shutil.copy2(ROOT / report["config"], config)
    else:
        shutil.copy2(source_root / db / first["config"], config)
    build, trimmed = _apply_within_budget(db, config, budget_bytes)
    run = _measure(db, label, source["settings"]["timeout"])
    indexes.reset(db)
    entry.update(
        build=_keep(build, directory),
        run=_keep(run, directory),
        config=config.name,
        trimmed_to_fit_budget=trimmed,
    )
    manifest.record(key, entry)


def _with_pass(steps: dict, later: dict, folder: str) -> dict:
    """The earlier steps with every measurement from one later pass swapped in."""
    combined = json.loads(json.dumps(steps))
    for key, entry in later.items():
        if key == "settings":
            continue
        db, label = key.split("/")
        moved = lambda name: f"../{folder}/{db}/{name}"
        if label == "baseline-check":
            combined[f"{db}/baseline-end"] = {"run": moved(entry["run"])}
        elif label in ("baseline-start", "baseline-end"):
            combined[key] = {"run": moved(entry["run"])}
        elif label == "maintenance":
            combined[key] = {name: moved(value) for name, value in entry.items()}
        else:
            combined[key].update(
                run=moved(entry["run"]),
                build=moved(entry["build"]),
                config=moved(entry["config"]),
                trimmed_to_fit_budget=entry["trimmed_to_fit_budget"],
            )
            if "recommend" in entry:
                combined[key]["recommend"] = moved(entry["recommend"])
    return combined


def _repeat_steps(
    name: str,
    folder: str,
    earlier: dict,
    config_root: Path,
    retime: dict[str, list[str]],
    repeat_recommendation: set[str],
    repeat_maintenance: set[str],
    baselines_first: bool,
) -> None:
    """Measure the chosen steps again and rebuild the summary with their numbers.

    Earlier passes stay on disk unchanged, and the combined summary goes in this pass's folder.
    """
    source_root = RESULTS / "experiments" / name
    settings = earlier["settings"]
    root = source_root / folder
    root.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(
        root / "manifest.json",
        {
            "source": name,
            "retime": retime,
            "repeat_recommendation": sorted(repeat_recommendation),
            "repeat_maintenance": sorted(repeat_maintenance),
        },
    )
    databases = list(retime)
    checked_first = databases if baselines_first else databases[:1]
    for db in checked_first:
        _baseline_check(root, manifest, source_root, earlier, db, True, baselines_first)
    for db in databases:
        for label in retime[db]:
            _retime(root, manifest, source_root, earlier, db, label, repeat_recommendation)
        if db in repeat_maintenance:
            directory = root / db
            directory.mkdir(parents=True, exist_ok=True)
            for config in (config_root / db).glob("*.sql"):
                if not (directory / config.name).exists():
                    shutil.copy2(config, directory)
            _maintenance(root, manifest, db, settings["budgets"], settings["methods"])
    for db in databases:
        if db not in checked_first:
            _baseline_check(root, manifest, source_root, earlier, db, False)
    summarize(
        source_root,
        SimpleNamespace(steps=_with_pass(earlier, manifest.steps, folder)),
        settings["databases"],
        settings["budgets"],
        settings["methods"],
        settings["timeout"],
        output=root,
    )
    print(f"Results: {root.relative_to(RESULTS.parent)}")


def remeasure(
    name: str,
    retime: dict[str, list[str]] = RETIME,
    repeat_recommendation: set[str] = REPEAT_RECOMMENDATION,
    repeat_maintenance: set[str] = REPEAT_MAINTENANCE,
) -> None:
    """The second pass. Its combined summary goes in remeasure/."""
    source_root = RESULTS / "experiments" / name
    first = json.loads((source_root / "manifest.json").read_text())
    _repeat_steps(name, "remeasure", first, source_root, retime, repeat_recommendation, repeat_maintenance, False)


def third_pass(
    name: str,
    retime: dict[str, list[str]] = THIRD_RETIME,
    repeat_recommendation: set[str] = THIRD_REPEAT_RECOMMENDATION,
    repeat_maintenance: set[str] = THIRD_REPEAT_MAINTENANCE,
) -> None:
    """The third pass, on top of the first two. Its combined summary goes in third-pass/.

    Every baseline runs first and in full, matching the first baseline's procedure. A
    session more than the drift limit away from the first pass in either direction stops
    there, because its timings could not be combined with the earlier passes.
    """
    source_root = RESULTS / "experiments" / name
    first = json.loads((source_root / "manifest.json").read_text())
    second = json.loads((source_root / "remeasure" / "manifest.json").read_text())
    earlier = _with_pass(first, second, "remeasure")
    _repeat_steps(
        name, "third-pass", earlier, source_root / "remeasure", retime, repeat_recommendation, repeat_maintenance, True
    )


def one_session(name: str, repeat_recommendation: set[str] = SESSION_REPEAT_RECOMMENDATION) -> None:
    """Time both baselines and every configuration again in one session.

    Each database gets a baseline before and after its configurations, as in the first pass,
    so every timing in the summary comes from this session. Index choices and recommendation
    costs come from the pass that made each choice. The summary goes in one-session/.
    """
    source_root = RESULTS / "experiments" / name
    first = json.loads((source_root / "manifest.json").read_text())
    second = json.loads((source_root / "remeasure" / "manifest.json").read_text())
    earlier = _with_pass(first, second, "remeasure")
    settings = first["settings"]
    timeout = settings["timeout"]
    folder = "one-session"
    root = source_root / folder
    root.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(
        root / "manifest.json",
        {"source": name, "retime": "all", "repeat_recommendation": sorted(repeat_recommendation)},
    )
    for db in settings["databases"]:
        _baseline(root, manifest, db, "baseline-start", timeout)
        for budget in settings["budgets"]:
            for method in settings["methods"]:
                _retime(root, manifest, source_root, earlier, db, f"{method}-b{budget:g}", repeat_recommendation)
        _baseline(root, manifest, db, "baseline-end", timeout)
        _maintenance(root, manifest, db, settings["budgets"], settings["methods"])
    summarize(
        source_root,
        SimpleNamespace(steps=_with_pass(earlier, manifest.steps, folder)),
        settings["databases"],
        settings["budgets"],
        settings["methods"],
        timeout,
        output=root,
    )
    print(f"Results: {root.relative_to(RESULTS.parent)}")

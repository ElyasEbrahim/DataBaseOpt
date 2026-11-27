"""One session that recommends and times every configuration, for the final results.

Fixed on 2026-11-24, before any of its results were seen:
- For each database and budget, greedy and sized (greedy with real index sizes) recommend once
  and feedback recommends three times, all in this session.
- After the recommendations, the timing phase measures a no-index baseline, then every
  configuration in an order shuffled with a fixed seed, then a second baseline.
- Maintenance is then measured on a throwaway copy for the baseline and every configuration.
- Each step is measured once and recorded. Running the command again resumes from the last
  recorded step and never re-measures one.
"""
from __future__ import annotations

import csv
import json
import random
import shutil
from pathlib import Path

from psycopg import sql

from . import indexes
from .common import ADMIN_DB, RESULTS, ROOT, connect, drop_database
from .experiment import MAINTENANCE_ROUNDS, Manifest, _apply_within_budget, _baseline, _keep, _measure, _read, _times
from .recommend import recommend
from .refresh import refresh

FOLDER = "final-session"
DATABASES = ["tpch_sf10", "job"]
BUDGETS = [10.0, 25.0, 50.0]
RUNS = {"greedy": 1, "sized": 1, "feedback": 3}
SEED = "2026-11-24"
TIMEOUT = 300


def all_labels(budgets: list[float], runs: dict[str, int]) -> list[str]:
    return [f"{m}-b{b:g}-r{r}" for b in budgets for m, count in runs.items() for r in range(1, count + 1)]


def _parse(label: str) -> tuple[str, float]:
    method, rest = label.split("-b", 1)
    return method, float(rest.split("-r")[0])


def _recommend(root: Path, manifest: Manifest, db: str, label: str) -> None:
    key = f"{db}/recommend/{label}"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    method, budget = _parse(label)
    indexes.reset(db)
    report = recommend(db, method, budget)
    directory = root / db
    folder = _keep(RESULTS / report["folder"], directory)
    config = directory / "configs" / f"{label}.sql"
    config.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / report["config"], config)
    manifest.record(key, {"recommend": folder, "config": f"configs/{label}.sql", "budget_bytes": report["budget_bytes"]})


def _time(root: Path, manifest: Manifest, db: str, label: str, timeout: int) -> None:
    key = f"{db}/time/{label}"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    directory = root / db
    step = manifest.steps[f"{db}/recommend/{label}"]
    indexes.reset(db)
    build, trimmed = _apply_within_budget(db, directory / step["config"], step["budget_bytes"])
    run = _measure(db, label, timeout)
    indexes.reset(db)
    manifest.record(key, {"build": _keep(build, directory), "run": _keep(run, directory), "trimmed_to_fit_budget": trimmed})


def _maintenance(root: Path, manifest: Manifest, db: str, labels: list[str]) -> None:
    key = f"{db}/maintenance"
    if key in manifest.steps:
        return
    print(f"=== {key}", flush=True)
    directory = root / db
    indexes.reset(db)
    copy = f"{db}_maint"
    drop_database(copy)
    with connect(ADMIN_DB) as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {} STRATEGY FILE_COPY").format(sql.Identifier(copy), sql.Identifier(db))
        )
    results = {}
    try:
        for label in ["baseline", *labels]:
            indexes.reset(copy)
            if label != "baseline":
                config = directory / manifest.steps[f"{db}/recommend/{label}"]["config"]
                shutil.rmtree(indexes.apply(copy, config))
            results[label] = _keep(refresh(copy, label, MAINTENANCE_ROUNDS), directory)
    finally:
        drop_database(copy)
    manifest.record(key, results)


def summarize(root: Path, manifest: Manifest, databases: list[str], labels: list[str], timeout: int) -> None:
    rows: list[dict] = []
    drift: dict[str, float] = {}
    for db in databases:
        directory = root / db
        start_folder = directory / manifest.steps[f"{db}/baseline-start"]["run"]
        end_folder = directory / manifest.steps[f"{db}/baseline-end"]["run"]
        start, end = _times(start_folder, timeout), _times(end_folder, timeout)
        unfinished = set(_read(start_folder, "summary.json")["timed_out"]) | set(_read(end_folder, "summary.json")["timed_out"])
        shared = [q for q in start if q not in unfinished]
        drift[db] = round(100 * (sum(end[q] for q in shared) / sum(start[q] for q in shared) - 1), 2)
        maintenance = manifest.steps[f"{db}/maintenance"]
        for label in ["baseline", *labels]:
            if label == "baseline":
                run, build, advice = start_folder, None, None
            else:
                timed = manifest.steps[f"{db}/time/{label}"]
                run = directory / timed["run"]
                build = _read(directory / timed["build"], "build.json")
                advice = _read(directory / manifest.steps[f"{db}/recommend/{label}"]["recommend"], "recommend.json")
            summary = _read(run, "summary.json")
            refreshed = _read(directory / maintenance[label], "refresh.json")
            rows.append(
                {
                    "database": db,
                    "label": label,
                    "workload_seconds": round(sum(_times(run, timeout).values()), 2),
                    "repeat_spread_percent": summary["repeat_spread_percent"],
                    "stable": summary["stable"],
                    "timeouts": len(summary["timed_out"]),
                    "result_mismatches": len(summary["result_mismatches"]),
                    "index_count": len(build["indexes"]) if build else 0,
                    "index_gb": round(build["index_bytes"] / 1024**3, 3) if build else 0.0,
                    "build_seconds": build["build_seconds"] if build else 0.0,
                    "recommendation_seconds": advice["recommendation_seconds"] if advice else 0.0,
                    "insert_seconds": refreshed["median_insert_seconds"],
                    "delete_seconds": refreshed["median_delete_seconds"],
                    "vacuum_seconds": refreshed["median_vacuum_seconds"],
                }
            )
    with (root / "summary.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (root / "summary.json").write_text(json.dumps({"baseline_drift_percent": drift, "rows": rows}, indent=2) + "\n")
    print(json.dumps({"baseline_drift_percent": drift}))
    for row in rows:
        print(
            f"{row['database']:10} {row['label']:18} {row['workload_seconds']:8.1f}s  spread {row['repeat_spread_percent']:5.2f}  "
            f"{row['index_count']:2} idx {row['index_gb']:.2f} GB  advice {row['recommendation_seconds']:.0f}s"
        )


def rehearse(name: str = "session-smoke") -> None:
    """Run the whole session path on SF1, resume it, and check the result before the real run.

    The detached launchers run this first and start the overnight session only if it passes.
    `./reproduce quick` runs only this.
    """
    from . import recommend as recommend_module
    from .indexes import list_indexes

    recommend_module.TRIAL_CEILING_SECONDS = 20  # shorter feedback trials, for this rehearsal only
    options = {"databases": ["tpch_sf1"], "budgets": [25.0], "runs": {"greedy": 1, "sized": 1, "feedback": 2}, "seed": "rehearsal", "timeout": 30}
    root = RESULTS / "experiments" / name / FOLDER
    if root.exists():
        # A rehearsal that resumed an earlier one would measure nothing and check nothing.
        print(f"=== removing the earlier rehearsal in {root.relative_to(RESULTS.parent)}", flush=True)
        shutil.rmtree(root)
    print("=== rehearsal on tpch_sf1", flush=True)
    final_session(name, **options)
    entries = sorted(str(path) for path in root.rglob("*"))
    final_session(name, **options)
    problems = []
    if sorted(str(path) for path in root.rglob("*")) != entries:
        problems.append("resuming measured something again")
    manifest = json.loads((root / "manifest.json").read_text())
    labels = all_labels(options["budgets"], options["runs"])
    expected = {f"tpch_sf1/{kind}/{label}" for kind in ("recommend", "time") for label in labels}
    expected |= {"tpch_sf1/order", "tpch_sf1/baseline-start", "tpch_sf1/baseline-end", "tpch_sf1/maintenance"}
    if expected - set(manifest):
        problems.append(f"missing steps {sorted(expected - set(manifest))}")
    with (root / "summary.csv").open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) != len(labels) + 1:
        problems.append(f"{len(rows)} summary rows instead of {len(labels) + 1}")
    if any(row["result_mismatches"] != "0" for row in rows):
        problems.append("a query returned a wrong answer")
    sized_report = json.loads(
        (root / "tpch_sf1" / manifest["tpch_sf1/recommend/sized-b25-r1"]["recommend"] / "recommend.json").read_text()
    )
    if not sized_report["indexes"]:
        problems.append("sized chose no index")
    with connect("tpch_sf1") as conn:
        if any(not index["constraint"] for index in list_indexes(conn)):
            problems.append("added indexes were left behind")
    with connect(ADMIN_DB) as conn:
        if conn.execute("SELECT count(*) FROM pg_database WHERE datname = %s", ["tpch_sf1_maint"]).fetchone()[0]:
            problems.append("the maintenance copy was left behind")
    if problems:
        raise SystemExit("Rehearsal failed: " + "; ".join(problems))
    print(f"Rehearsal passed. Sized chose {sized_report['indexes']}.", flush=True)


def final_session(
    name: str,
    databases: list[str] = DATABASES,
    budgets: list[float] = BUDGETS,
    runs: dict[str, int] = RUNS,
    seed: str = SEED,
    timeout: int = TIMEOUT,
) -> None:
    root = RESULTS / "experiments" / name / FOLDER
    root.mkdir(parents=True, exist_ok=True)
    settings = {"databases": databases, "budgets": budgets, "runs": runs, "seed": seed, "timeout": timeout}
    manifest = Manifest(root / "manifest.json", settings)
    labels = all_labels(budgets, runs)
    for db in databases:
        # Recommendations first: every method's first run at every budget, then feedback's later runs.
        for run in range(1, max(runs.values()) + 1):
            for budget in budgets:
                for method, count in runs.items():
                    if run <= count:
                        _recommend(root, manifest, db, f"{method}-b{budget:g}-r{run}")
        order_key = f"{db}/order"
        if order_key not in manifest.steps:
            order = list(labels)
            random.Random(f"{seed}/{db}").shuffle(order)
            manifest.record(order_key, {"order": order})
        _baseline(root, manifest, db, "baseline-start", timeout)
        for label in manifest.steps[order_key]["order"]:
            _time(root, manifest, db, label, timeout)
        _baseline(root, manifest, db, "baseline-end", timeout)
        _maintenance(root, manifest, db, labels)
    summarize(root, manifest, databases, labels, timeout)
    print(f"Results: {root.relative_to(RESULTS.parent)}")

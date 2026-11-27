"""Choose indexes under a storage budget.

All methods share the same candidates, cost estimates, and budget.

- `greedy` trusts the planner. At each step it takes the single-column index, or the
  widening of a chosen index, with the largest estimated saving per byte.
- `sized` is greedy that builds each chosen index to learn its real size, and times nothing.
- `feedback` asks the same search for its next index, builds it, runs the queries whose
  plans change, and keeps the index only if the real workload gets faster.
"""
from __future__ import annotations

import json
import math
import statistics
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator

from psycopg import sql

from .candidates import Index, Workload, analyze_workload, tuning_queries
from .common import RESULTS, ROOT, connect
from .costmodel import WhatIfCosts
from .indexes import list_indexes, reset
from .runner import Query, _execute

# Stop searching when the best step saves less than this share of estimated cost.
MIN_ESTIMATED_GAIN = 0.001
MIN_SIZE_STEP = 8192

# Feedback limits, fixed before any comparison was run.
TRIAL_CEILING_SECONDS = 120
MAX_TRIALS = 40
MAX_REJECTIONS_IN_A_ROW = 8
# A kept index must save this share of the current workload time...
MIN_WORKLOAD_GAIN = 0.005
# ...and this share of the time of the queries it changes, which is the noise limit.
MIN_CHANGED_GAIN = 0.05


@dataclass(frozen=True)
class Action:
    index: Index
    replaces: Index | None
    estimated_cost: float
    size_delta: int


def _moves(workload: Workload, config: list[Index], banned: set[Index]) -> Iterator[tuple[Index, Index | None]]:
    members = set(config)
    for index in workload.singles:
        covered = any(m.table == index.table and m.columns[0] == index.columns[0] for m in members)
        if index not in banned and not covered:
            yield index, None
    for chosen in config:
        for wider in workload.extensions(chosen):
            if wider not in members and wider not in banned:
                yield wider, chosen


def next_action(costs: WhatIfCosts, config: list[Index], budget: int, banned: set[Index]) -> Action | None:
    members = frozenset(config)
    used = sum(costs.size(index) for index in members)
    current = costs.workload_cost(members)
    best, best_ratio = None, 0.0
    for index, replaces in _moves(costs.workload, config, banned):
        delta = costs.size(index) - (costs.size(replaces) if replaces else 0)
        if used + delta > budget:
            continue
        estimated = costs.workload_cost((members - {replaces}) | {index})
        benefit = current - estimated
        if benefit < MIN_ESTIMATED_GAIN * current:
            continue
        ratio = benefit / max(delta, MIN_SIZE_STEP)
        if ratio > best_ratio:
            best, best_ratio = Action(index, replaces, estimated, delta), ratio
    return best


def _after(config: list[Index], action: Action) -> list[Index]:
    if action.replaces is None:
        return config + [action.index]
    return [action.index if index == action.replaces else index for index in config]


def greedy(costs: WhatIfCosts, budget: int) -> tuple[list[Index], list[dict]]:
    config: list[Index] = []
    steps = []
    while (action := next_action(costs, config, budget, set())) is not None:
        config = _after(config, action)
        steps.append(
            {
                "index": str(action.index),
                "replaces": str(action.replaces) if action.replaces else None,
                "estimated_workload_cost": round(action.estimated_cost, 1),
                "estimated_bytes": costs.size(action.index),
            }
        )
        print(f"  chose {action.index}, estimated cost {action.estimated_cost:,.0f}", flush=True)
    return config, steps


def _timed(dbname: str, query: Query, limit: float) -> tuple[bool, float]:
    status, seconds, _, error = _execute(dbname, query, max(1, math.ceil(limit)))
    if status == "error":
        raise RuntimeError(f"{query.name} failed: {error}")
    return status == "ok", seconds


def _baseline_times(dbname: str, queries: list[Query]) -> tuple[dict[str, float], set[str]]:
    """One warm-up pass, then the median of two timed passes."""
    times: dict[str, float] = {}
    unfinished: set[str] = set()
    for query in queries:
        if not _timed(dbname, query, TRIAL_CEILING_SECONDS)[0]:
            unfinished.add(query.name)
            times[query.name] = float(TRIAL_CEILING_SECONDS)
    for query in queries:
        if query.name in unfinished:
            continue
        samples = [_timed(dbname, query, TRIAL_CEILING_SECONDS) for _ in range(2)]
        if all(finished for finished, _ in samples):
            times[query.name] = statistics.median(seconds for _, seconds in samples)
        else:
            unfinished.add(query.name)
            times[query.name] = float(TRIAL_CEILING_SECONDS)
    return times, unfinished


def _shape(node: dict) -> str:
    children = ",".join(_shape(child) for child in node.get("Plans", []))
    return f"{node['Node Type']}:{node.get('Relation Name', '')}:{node.get('Index Name', '')}({children})"


def _plans(conn, queries: list[Query]) -> dict[str, str]:
    return {
        query.name: _shape(conn.execute("EXPLAIN (FORMAT JSON) " + query.text).fetchone()[0][0]["Plan"])
        for query in queries
    }


def _build(conn, index: Index) -> tuple[str, int, float]:
    before = {item["name"] for item in list_indexes(conn)}
    started = time.perf_counter()
    conn.execute(index.sql)
    seconds = time.perf_counter() - started
    built = next(item for item in list_indexes(conn) if item["name"] not in before)
    return built["name"], built["bytes"], seconds


def _drop(conn, name: str) -> None:
    conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(name)))


def _time_changed(
    dbname: str, queries: list[Query], times: dict[str, float], unfinished: set[str]
) -> tuple[dict[str, float], str | None]:
    """Run each changed query twice and keep the warmed time. Stop at a clear regression."""
    measured: dict[str, float] = {}
    for query in sorted(queries, key=lambda item: times[item.name], reverse=True):
        before = times[query.name]
        limit = min(TRIAL_CEILING_SECONDS, max(2 * before, before + 10))
        finished, seconds = _timed(dbname, query, limit)
        if finished:
            finished, seconds = _timed(dbname, query, limit)
        if finished:
            measured[query.name] = seconds
        elif query.name in unfinished:
            measured[query.name] = before
        else:
            return measured, query.name
    return measured, None


def feedback(dbname: str, costs: WhatIfCosts, budget: int) -> tuple[list[Index], list[dict], dict]:
    queries = costs.workload.queries
    phases = {"baseline": 0.0, "whatif": 0.0, "build": 0.0, "execute": 0.0}
    started = time.perf_counter()
    times, unfinished = _baseline_times(dbname, queries)
    phases["baseline"] = time.perf_counter() - started
    print(f"  baseline {sum(times.values()):.1f}s, unfinished {sorted(unfinished)}", flush=True)

    config: list[Index] = []
    names: dict[Index, str] = {}
    banned: set[Index] = set()
    trials: list[dict] = []
    rejected_in_a_row = 0
    try:
        with connect(dbname) as conn:
            plans = _plans(conn, queries)
            while len(trials) < MAX_TRIALS and rejected_in_a_row < MAX_REJECTIONS_IN_A_ROW:
                started = time.perf_counter()
                costs.hide_added_indexes()
                action = next_action(costs, config, budget, banned)
                phases["whatif"] += time.perf_counter() - started
                if action is None:
                    break

                name, real_bytes, build_seconds = _build(conn, action.index)
                phases["build"] += build_seconds
                costs.real_sizes[action.index] = real_bytes
                trial = {
                    "index": str(action.index),
                    "replaces": str(action.replaces) if action.replaces else None,
                    "real_bytes": real_bytes,
                    "build_seconds": round(build_seconds, 3),
                }
                used = sum(costs.real_sizes[index] for index in config if index != action.replaces)
                if used + real_bytes > budget:
                    _drop(conn, name)
                    banned.add(action.index)
                    rejected_in_a_row += 1
                    trials.append({**trial, "decision": "reject", "reason": "real size exceeds budget"})
                    print(f"  reject {action.index}: real size exceeds budget", flush=True)
                    continue
                if action.replaces is not None:
                    _drop(conn, names[action.replaces])

                after = _plans(conn, queries)
                changed = [query for query in queries if after[query.name] != plans[query.name]]
                started = time.perf_counter()
                measured, regressed = _time_changed(dbname, changed, times, unfinished)
                phases["execute"] += time.perf_counter() - started

                changed_before = sum(times[query.name] for query in changed)
                gain = sum(times[name_] - seconds for name_, seconds in measured.items())
                required = max(MIN_WORKLOAD_GAIN * sum(times.values()), MIN_CHANGED_GAIN * changed_before)
                if regressed:
                    keep, reason = False, f"{regressed} exceeded its time limit"
                elif not changed:
                    keep, reason = False, "no query plan changed"
                elif gain < required:
                    keep, reason = False, f"saved {gain:.2f}s, needed {required:.2f}s"
                else:
                    keep, reason = True, f"saved {gain:.2f}s, needed {required:.2f}s"

                trials.append(
                    {
                        **trial,
                        "changed_queries": [query.name for query in changed],
                        "seconds_before": round(changed_before, 3),
                        "seconds_after": {key: round(value, 3) for key, value in measured.items()},
                        "gain_seconds": round(gain, 3),
                        "required_seconds": round(required, 3),
                        "decision": "keep" if keep else "reject",
                        "reason": reason,
                    }
                )
                print(f"  {'keep' if keep else 'reject'} {action.index}: {reason}", flush=True)

                if keep:
                    config = _after(config, action)
                    names[action.index] = name
                    names.pop(action.replaces, None)
                    times.update(measured)
                    unfinished -= {key for key, value in measured.items() if value < TRIAL_CEILING_SECONDS}
                    plans = after
                    rejected_in_a_row = 0
                else:
                    _drop(conn, name)
                    if action.replaces is not None:
                        names[action.replaces], _, rebuild_seconds = _build(conn, action.replaces)
                        phases["build"] += rebuild_seconds
                    banned.add(action.index)
                    rejected_in_a_row += 1
    finally:
        reset(dbname)
    stats = {
        "phase_seconds": {key: round(value, 3) for key, value in phases.items()},
        "trials": len(trials),
        "kept": sum(trial["decision"] == "keep" for trial in trials),
        "final_tuning_seconds": round(sum(times.values()), 3),
        "still_unfinished": sorted(unfinished),
    }
    return config, trials, stats


def sized(dbname: str, costs: WhatIfCosts, budget: int) -> tuple[list[Index], list[dict], dict]:
    """The greedy search, but each chosen index is built to learn its real size. No query is timed.

    This is feedback without the execution check, so comparing the two isolates what timing adds.
    """
    phases = {"whatif": 0.0, "build": 0.0}
    config: list[Index] = []
    names: dict[Index, str] = {}
    banned: set[Index] = set()
    steps: list[dict] = []
    try:
        with connect(dbname) as conn:
            while len(steps) < 500:
                started = time.perf_counter()
                costs.hide_added_indexes()
                action = next_action(costs, config, budget, banned)
                phases["whatif"] += time.perf_counter() - started
                if action is None:
                    break
                name, real_bytes, build_seconds = _build(conn, action.index)
                phases["build"] += build_seconds
                costs.real_sizes[action.index] = real_bytes
                step = {
                    "index": str(action.index),
                    "replaces": str(action.replaces) if action.replaces else None,
                    "real_bytes": real_bytes,
                    "build_seconds": round(build_seconds, 3),
                }
                used = sum(costs.real_sizes[index] for index in config if index != action.replaces)
                if used + real_bytes > budget:
                    _drop(conn, name)
                    banned.add(action.index)
                    steps.append({**step, "decision": "reject", "reason": "real size exceeds budget"})
                    continue
                if action.replaces is not None:
                    _drop(conn, names.pop(action.replaces))
                config = _after(config, action)
                names[action.index] = name
                steps.append({**step, "decision": "keep"})
                print(f"  chose {action.index}, real size {real_bytes / 1024**2:.0f} MB", flush=True)
    finally:
        reset(dbname)
    stats = {
        "phase_seconds": {key: round(value, 3) for key, value in phases.items()},
        "trials": len(steps),
        "kept": sum(step["decision"] == "keep" for step in steps),
    }
    return config, steps, stats


def recommend(dbname: str, method: str, budget_percent: float) -> dict:
    started = time.perf_counter()
    queries = tuning_queries(dbname)
    with connect(dbname) as conn:
        added = [item["name"] for item in list_indexes(conn) if not item["constraint"]]
        if added:
            raise SystemExit(f"{dbname} has added indexes. Run ./bench indexes reset --db {dbname} first.")
        database_bytes = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        budget = int(database_bytes * budget_percent / 100)
        workload = analyze_workload(conn, queries)
        costs = WhatIfCosts(conn, workload)
        print(
            f"{dbname} {method}: budget {budget / 1024**3:.3f} GB, {len(queries)} tuning queries, "
            f"{len(workload.singles)} single-column candidates",
            flush=True,
        )
        if method == "greedy":
            selected, details = greedy(costs, budget)
            stats: dict = {}
        elif method == "sized":
            selected, details, stats = sized(dbname, costs, budget)
        else:
            selected, details, stats = feedback(dbname, costs, budget)
        estimated_bytes = sum(costs.size(index) for index in selected)
        plans, cache_hits = costs.plans, costs.cache_hits
        conn.execute("SELECT hypopg_reset()")
    seconds = time.perf_counter() - started

    stem = f"{dbname}_{method}_b{budget_percent:g}"
    config = ROOT / "configs" / "generated" / f"{stem}.sql"
    config.parent.mkdir(parents=True, exist_ok=True)
    header = f"-- {method} recommendation for {dbname}, budget {budget_percent:g}% ({budget / 1024**3:.3f} GB)"
    config.write_text("\n".join([header, *(f"{index.sql};" for index in selected)]) + "\n")

    report = {
        "database": dbname,
        "method": method,
        "budget_percent": budget_percent,
        "budget_bytes": budget,
        "database_bytes": database_bytes,
        "tuning_queries": [query.name for query in queries],
        "single_column_candidates": len(workload.singles),
        "recommendation_seconds": round(seconds, 3),
        "whatif_plans": plans,
        "whatif_cache_hits": cache_hits,
        "llm_tokens": 0,
        "indexes": [str(index) for index in selected],
        "selected_bytes_as_known": estimated_bytes,
        "config": str(config.relative_to(ROOT)),
        **stats,
        "details": details,
    }
    out = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}_{dbname}_recommend_{method}_b{budget_percent:g}"
    out.mkdir(parents=True)
    report["folder"] = out.name
    (out / "recommend.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {key: value for key, value in report.items() if key not in ("details", "tuning_queries")},
            indent=2,
        )
    )
    print(f"Results: {out.relative_to(RESULTS.parent)}")
    return report

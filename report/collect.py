"""Collect every number the report uses from the final overnight session and its repeat.

Run from the project root:  python3 report/collect.py
It writes report/data.json, which build.py turns into the English and Chinese reports. The final
session's numbers are at the top level, and the repeat session's, which only Section 5.4 uses,
are under "repeat". check.py and compare.py reuse these functions.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from analysis import compare  # noqa: E402

ROOT = HERE.parent
MAIN = ROOT / "results" / "experiments" / "main"
SESSION = MAIN / "final-session"
REPEAT = MAIN / "repeat-session"
TIMEOUT = 300.0
BUDGETS = (10, 25, 50)
RUNS = {"greedy": 1, "sized": 1, "feedback": 3}
LABELS = {"tpch_sf10": "TPC-H SF10", "job": "JOB"}
# Result folders are named in UTC. The report gives times in UTC+8, where the session ran.
OFFSET = dt.timedelta(hours=8)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text())


def medians(folder: Path) -> dict[str, float]:
    """Median seconds per query, with a timed-out query counted at the limit."""
    with (folder / "summary.csv").open(newline="") as handle:
        return {
            row["query"]: float(row["median_seconds"]) if row["status"] == "ok" else TIMEOUT
            for row in csv.DictReader(handle)
        }


def measured(folder: Path, query: str) -> list[float]:
    with (folder / "queries.csv").open(newline="") as handle:
        rows = [row for row in csv.DictReader(handle) if row["query"] == query and row["phase"] == "measured"]
    return [float(row["seconds"]) for row in sorted(rows, key=lambda row: int(row["repeat"]))]


def run_info(folder: Path) -> dict:
    summary = read_json(folder / "summary.json")
    return {
        "repeats": summary["repeat_totals_seconds"],
        "spread_percent": summary["repeat_spread_percent"],
        "stable": summary["stable"],
        "timed_out": summary["timed_out"],
        "mismatches": len(summary["result_mismatches"]),
        "verified": summary.get("results_verified"),
    }


def local(folder_name: str) -> dt.datetime:
    return dt.datetime.strptime(folder_name[:15], "%Y%m%d-%H%M%S") + OFFSET


def finished(folder: Path) -> dt.datetime:
    """When a run ended: its start plus every execution, warm-ups and timeouts included.

    File times would serve too, but a copy or a git checkout does not keep them.
    """
    started = dt.datetime.fromisoformat(read_json(folder / "meta.json")["started_at"])
    with (folder / "queries.csv").open(newline="") as handle:
        seconds = sum(float(row["seconds"]) for row in csv.DictReader(handle))
    return started + dt.timedelta(seconds=seconds) + OFFSET


def index_entries(build: dict) -> list[dict]:
    entries = []
    for item in build["indexes"]:
        match = re.search(r"ON public\.(\w+) USING btree \((.*)\)$", item["definition"])
        entries.append({"table": match.group(1), "columns": match.group(2), "bytes": item["bytes"]})
    return entries


def held_out_names(names: list[str]) -> set[str]:
    """The last variant of each JOB template, such as 1d or 33c."""
    last: dict[str, str] = {}
    for name in names:
        template, variant = name[:-1], name[-1]
        if variant > last.get(template, ""):
            last[template] = variant
    return {template + variant for template, variant in last.items()}


def labels_for(budget: int) -> list[str]:
    return [f"{m}-b{budget}-r{r}" for m, count in RUNS.items() for r in range(1, count + 1)]


def collect(session: Path = SESSION) -> dict:
    m = read_json(session / "manifest.json")
    data: dict = {"timeout_seconds": TIMEOUT, "databases": {}}
    phases = {}
    for db in LABELS:
        directory = session / db
        start_folder = directory / m[f"{db}/baseline-start"]["run"]
        end_folder = directory / m[f"{db}/baseline-end"]["run"]
        start, end = medians(start_folder), medians(end_folder)
        finishers = [q for q in start if start[q] < TIMEOUT and end[q] < TIMEOUT]
        reference = {q: (start[q] + end[q]) / 2 for q in start}
        held = held_out_names(list(start)) if db == "job" else set()
        timing_end = finished(end_folder)
        recommend_ends = sorted(local(v["recommend"]) for k, v in m.items() if k.startswith(f"{db}/recommend/"))
        phases[db] = {
            "recommend_last": recommend_ends[-1].strftime("%H:%M"),
            "timing_start": local(start_folder.name).strftime("%H:%M"),
            "timing_end": timing_end.strftime("%H:%M"),
        }
        entry: dict = {
            "label": LABELS[db],
            "queries": len(start),
            "finishers": len(finishers),
            "held_out_queries": len(held),
            "drift_percent": round(100 * (sum(end[q] for q in finishers) / sum(start[q] for q in finishers) - 1), 2),
            "baseline": {},
            "environment": read_json(start_folder / "meta.json")["environment"],
            "configs": {},
            "maintenance": {},
            "comparisons": {},
            "groups": {},
        }
        for name, folder, times in (("start", start_folder, start), ("end", end_folder, end)):
            entry["baseline"][name] = {
                "total": round(sum(times.values()), 2),
                "finishers": round(sum(times[q] for q in finishers), 2),
                "tuning": round(sum(v for q, v in times.items() if q not in held), 2),
                "held_out": round(sum(v for q, v in times.items() if q in held), 2),
                "time": local(folder.name).strftime("%H:%M"),
                **run_info(folder),
            }
        for label, folder in m[f"{db}/maintenance"].items():
            refresh = read_json(directory / folder / "refresh.json")
            entry["maintenance"][label] = {
                "insert": refresh["median_insert_seconds"],
                "delete": refresh["median_delete_seconds"],
                "vacuum": refresh["median_vacuum_seconds"],
                "rows_inserted": refresh["rounds"][0]["rows_inserted"],
            }
        for budget in BUDGETS:
            for label in labels_for(budget):
                method, run = label.split("-b")[0], int(label.rsplit("-r", 1)[1])
                timed, step = m[f"{db}/time/{label}"], m[f"{db}/recommend/{label}"]
                run_folder = directory / timed["run"]
                build = read_json(directory / timed["build"] / "build.json")
                advice = read_json(directory / step["recommend"] / "recommend.json")
                times = medians(run_folder)
                trials = advice.get("details", []) if method == "feedback" else []
                slower = sorted(
                    (q for q in times if times[q] >= reference[q] * 1.2 and times[q] - reference[q] >= 0.5),
                    key=lambda q: times[q] - reference[q],
                    reverse=True,
                )
                entry["configs"][label] = {
                    "method": method,
                    "budget": budget,
                    "run": run,
                    "budget_bytes": advice["budget_bytes"],
                    "database_bytes": advice["database_bytes"],
                    "workload_seconds": round(sum(times.values()), 2),
                    "finishers_seconds": round(sum(times[q] for q in finishers), 2),
                    "tuning_seconds": round(sum(v for q, v in times.items() if q not in held), 2),
                    "held_out_seconds": round(sum(v for q, v in times.items() if q in held), 2),
                    "slower_queries": len(slower),
                    "worst_regressions": [{"query": q, "before": reference[q], "after": times[q]} for q in slower[:3]],
                    "index_count": len(build["indexes"]),
                    "index_bytes": build["index_bytes"],
                    "estimated_bytes": advice["selected_bytes_as_known"],
                    "build_seconds": build["build_seconds"],
                    "recommendation_seconds": advice["recommendation_seconds"],
                    "whatif_plans": advice["whatif_plans"],
                    "llm_tokens": advice.get("llm_tokens", 0),
                    "candidates": advice["single_column_candidates"],
                    "tuning_queries": len(advice["tuning_queries"]),
                    "trials": advice.get("trials", 0),
                    "kept": advice.get("kept", len(build["indexes"])),
                    "early_stops": sum("time limit" in str(t.get("reason")) for t in trials),
                    "close_decisions": sum(
                        "gain_seconds" in t and "time limit" not in t["reason"] and abs(t["gain_seconds"] - t["required_seconds"]) < 0.5
                        for t in trials
                    ),
                    "rejected_small_gains": [
                        {"index": t["index"], "saved": t["gain_seconds"], "required": t["required_seconds"]}
                        for t in trials
                        if t.get("decision") == "reject" and "gain_seconds" in t and 0 < t["gain_seconds"] < t["required_seconds"]
                    ],
                    "phase_seconds": advice.get("phase_seconds"),
                    "indexes": index_entries(build),
                    "q17_q20": {q: times[q] for q in ("q17", "q20") if q in times},
                    "time": local(run_folder.name).strftime("%H:%M"),
                    "q01": measured(run_folder, "q01") if db == "tpch_sf10" else [],
                    **run_info(run_folder),
                }
            greedy_folder = directory / m[f"{db}/time/greedy-b{budget}-r1"]["run"]
            for label in labels_for(budget)[1:]:
                result = compare(greedy_folder, directory / m[f"{db}/time/{label}"]["run"], seed=f"{db}/{label}")
                entry["comparisons"][label] = {
                    key: result[key]
                    for key in (
                        "ratio", "noise_interval", "mix_interval", "geomean_ratio", "geomean_interval",
                        "wilcoxon_p", "wilcoxon_n", "faster", "slower", "every_repeat_faster", "every_repeat_slower", "queries",
                    )
                }
            groups: list[list[int]] = []
            seen: dict[frozenset, int] = {}
            for run in range(1, RUNS["feedback"] + 1):
                key = frozenset((i["table"], i["columns"]) for i in entry["configs"][f"feedback-b{budget}-r{run}"]["indexes"])
                if key in seen:
                    groups[seen[key]].append(run)
                else:
                    seen[key] = len(groups)
                    groups.append([run])
            entry["groups"][str(budget)] = groups
        shared = finishers
        increase = sum(end[q] - start[q] for q in shared)
        top = sorted(shared, key=lambda q: abs(end[q] - start[q]), reverse=True)[:3]
        entry["drift_analysis"] = {
            "top_queries": top,
            "top_share_percent": round(100 * sum(end[q] - start[q] for q in top) / increase, 1) if increase else 0.0,
            "top_changes": [{"query": q, "start": start[q], "end": end[q]} for q in top],
        }
        data["databases"][db] = entry

    # A reproduction still running has no closing log line, and only the original session
    # recorded how busy the Mac was before it started.
    log_file, state_file = session / "run.log", session / "mac_state_before.txt"
    log = log_file.read_text().strip().splitlines() if log_file.exists() else []
    starts = [m for line in log if (m := re.match(r"started (\S+ \S+)", line))]
    ends = [(line, m) for line in log if (m := re.match(r"finished (\S+ \S+)", line))]
    started = starts[0] if starts else None
    ended = ends[-1][1] if ends else None
    idle = re.search(r"cpu idle percent: ([\d.]+)", state_file.read_text()) if state_file.exists() else None
    to_local = lambda match: (dt.datetime.fromisoformat(match.group(1)) + OFFSET).strftime("%Y-%m-%d %H:%M") if match else None
    data["session"] = {
        "start": to_local(started),
        "end": to_local(ended),
        "exit_line": ends[-1][0] if ends else None,
        "idle_percent_before": float(idle.group(1)) if idle else None,
        "phases": phases,
    }
    return data


def report_data() -> dict:
    """Everything report/data.json holds."""
    data = collect(SESSION)
    if (REPEAT / "summary.json").exists():
        data["repeat"] = collect(REPEAT)
    return data


def write(data: dict, out: Path) -> None:
    out.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect the report's numbers, or one session's.")
    parser.add_argument("--session", type=Path, help="collect only this final-session folder")
    parser.add_argument("--out", type=Path, default=HERE / "data.json", help="the JSON file to write")
    args = parser.parse_args()
    write(collect(args.session.resolve()) if args.session else report_data(), args.out)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

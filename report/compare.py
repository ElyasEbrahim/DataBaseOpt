"""Compare a reproduction of the final session with the results the report uses.

Run from the project root after ./reproduce full:  python3 report/compare.py
It prints the comparison and writes it, as Markdown, next to the reproduction's results.
Absolute times depend on the machine, so it judges the relative results: whether each of the
report's findings holds again, with the report's noise level of 5%.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from collect import BUDGETS, LABELS, RUNS, collect  # noqa: E402

ROOT = HERE.parent
REPRODUCTION = ROOT / "results" / "experiments" / "reproduction" / "final-session"
NOISE = 0.05
STEPS = len(LABELS) * (2 * len(BUDGETS) * sum(RUNS.values()) + 4)  # recommend and time each, order, 2 baselines, maintenance


def runs(d: dict, db: str, budgets: tuple[int, ...], method: str = "feedback") -> list[dict]:
    e = d["databases"][db]
    return [e["comparisons"][f"{method}-b{b}-r{r}"] for b in budgets for r in range(1, RUNS[method] + 1)]


def percent(values: list[float]) -> str:
    lo, hi = f"{min(values):.0f}", f"{max(values):.0f}"
    return f"{lo}%" if lo == hi else f"{lo}–{hi}%"


def direction(found: list[dict], faster: bool) -> tuple[bool, str]:
    gains = [100 * (1 - c["ratio"]) for c in found]
    passing = [g for g in gains if (g > 100 * NOISE if faster else g < -100 * NOISE)]
    word = "faster" if faster else "slower"
    shown = gains if faster else [-g for g in gains]
    return len(passing) == len(found), f"{len(passing)} of {len(found)} runs, {percent(shown)} {word}"


def findings(d: dict) -> list[tuple[str, bool, str]]:
    per_query = runs(d, "job", (25, 50))
    significant = [c for c in per_query if c["geomean_ratio"] < 1 and c["wilcoxon_p"] < 0.05]
    p_values = [c["wilcoxon_p"] for c in per_query]
    wrong = sum(
        c["mismatches"] for e in d["databases"].values() for c in [*e["configs"].values(), *e["baseline"].values()]
    )
    run_count = sum(len(e["configs"]) + len(e["baseline"]) for e in d["databases"].values())
    return [
        (
            "On TPC-H SF10, feedback finishes the workload more than 5% faster than greedy in every run at every budget",
            *direction(runs(d, "tpch_sf10", BUDGETS), faster=True),
        ),
        (
            "On JOB at the 25% and 50% budgets, feedback is more than 5% faster than greedy in every run",
            *direction(runs(d, "job", (25, 50)), faster=True),
        ),
        (
            "On JOB at the 10% budget, feedback is more than 5% slower than greedy in every run",
            *direction(runs(d, "job", (10,)), faster=False),
        ),
        (
            "On JOB at the 25% and 50% budgets, feedback is not faster per query: no run's geometric mean is "
            "significantly lower (Wilcoxon p < 0.05)",
            not significant,
            f"{len(significant)} of {len(per_query)} runs significant, p = {min(p_values):.2f}–{max(p_values):.2f}",
        ),
        ("Every query returns the correct answer in every run", wrong == 0, f"{wrong} wrong answers in {run_count} runs"),
    ]


def name(label: str) -> str:
    """greedy-b10-r1 as greedy at 10%, and feedback-b10-r2 as feedback at 10%, run 2."""
    if label not in {f"{m}-b{b}-r{r}" for m, n in RUNS.items() for b in BUDGETS for r in range(1, n + 1)}:
        return label
    method, rest = label.split("-b")
    budget, run = rest.split("-r")
    return f"{method} at {budget}%" + (f", run {run}" if RUNS[method] > 1 else "")


def kind(ratio: float) -> str:
    return "faster" if ratio < 1 - NOISE else "slower" if ratio > 1 + NOISE else "within 5%"


def relative(ratio: float) -> str:
    return f"{100 * (1 - ratio):.1f}% faster" if ratio < 1 else f"{100 * (ratio - 1):.1f}% slower"


def config_rows(d: dict, db: str) -> dict[str, tuple[float, float | None]]:
    """Workload seconds, and the ratio to greedy at the same budget, for every configuration."""
    e = d["databases"][db]
    rows = {"no new indexes": (statistics.mean([e["baseline"]["start"]["total"], e["baseline"]["end"]["total"]]), None)}
    for label, c in e["configs"].items():
        compared = e["comparisons"].get(label)
        rows[label] = (c["workload_seconds"], compared["ratio"] if compared else None)
    return rows


def costs(d: dict, db: str, method: str) -> tuple[list[float], list[float], list[float]]:
    found = [c for c in d["databases"][db]["configs"].values() if c["method"] == method]
    return (
        [c["index_bytes"] / 1024**3 for c in found],
        [c["recommendation_seconds"] for c in found],
        [c["build_seconds"] for c in found],
    )


def span(values: list[float], digits: int) -> str:
    lo, hi = f"{min(values):.{digits}f}", f"{max(values):.{digits}f}"
    return lo if lo == hi else f"{lo}–{hi}"


def report(original: dict, reproduction: dict, where: Path) -> tuple[str, bool]:
    lines = ["# Reproduction compared with the report", ""]
    so, sr = original["session"], reproduction["session"]
    lines += [
        f"- Report: `results/experiments/main/final-session`, {so['start']} to {so['end']} (UTC+8).",
        f"- Reproduction: `{where}`, {sr['start'] or '?'} to {sr['end'] or 'still running'} (UTC+8).",
        "",
        "Absolute times depend on the machine, so this compares relative results. As in the report, "
        "differences under 5% count as noise.",
        "",
        "## The report's findings",
        "",
        "| Finding | Report | Reproduction | Holds again |",
        "| --- | --- | --- | --- |",
    ]
    held = 0
    pairs = list(zip(findings(original), findings(reproduction)))
    for (text, ok_o, detail_o), (_, ok_r, detail_r) in pairs:
        held += ok_r
        lines.append(f"| {text} | {'yes' if ok_o else 'no'}: {detail_o} | {'yes' if ok_r else 'no'}: {detail_r} | {'yes' if ok_r == ok_o else '**no**'} |")
    agree = all(ok_r == ok_o for (_, ok_o, _), (_, ok_r, _) in pairs)
    lines += ["", f"**{held} of {len(pairs)} findings hold in the reproduction{', as in the report' if agree else ''}.**", ""]

    for db, label in LABELS.items():
        rows_o, rows_r = config_rows(original, db), config_rows(reproduction, db)
        lines += [
            f"## {label}: workload time",
            "",
            "Seconds to run the whole workload once, and the change against greedy at the same budget. "
            "A query that timed out counts at the time limit.",
            "",
            "| Configuration | Report | vs greedy | Reproduction | vs greedy | Same result |",
            "| --- | ---: | ---: | ---: | ---: | --- |",
        ]
        same = compared = 0
        for label, (seconds_o, ratio_o) in rows_o.items():
            seconds_r, ratio_r = rows_r[label]
            if ratio_o is None:
                cells = ["", "", ""]
            else:
                compared += 1
                matched = kind(ratio_o) == kind(ratio_r)
                same += matched
                cells = [relative(ratio_o), relative(ratio_r), "yes" if matched else f"**no**: {kind(ratio_o)}, then {kind(ratio_r)}"]
            lines.append(f"| {name(label)} | {seconds_o:.1f} | {cells[0]} | {seconds_r:.1f} | {cells[1]} | {cells[2]} |")
        lines += ["", f"{same} of {compared} comparisons with greedy fall on the same side of the 5% noise level.", ""]

    lines += [
        "## Costs",
        "",
        "Ranges over every budget and run.",
        "",
        "| Database | Method | Index storage (GB), report | reproduction | Recommendation (s), report | reproduction | Build (s), report | reproduction |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for db, label in LABELS.items():
        for method in RUNS:
            (gb_o, rec_o, build_o), (gb_r, rec_r, build_r) = costs(original, db, method), costs(reproduction, db, method)
            lines.append(
                f"| {label} | {method} | {span(gb_o, 2)} | {span(gb_r, 2)} | {span(rec_o, 0)} | {span(rec_r, 0)} | "
                f"{span(build_o, 1)} | {span(build_r, 1)} |"
            )
    lines += ["", "## Timing stability", "", "| Database | Stable runs, report | reproduction | Baseline drift, report | reproduction |", "| --- | ---: | ---: | ---: | ---: |"]
    for db, label in LABELS.items():
        def stable(d: dict) -> str:
            e = d["databases"][db]
            found = [*e["configs"].values(), *e["baseline"].values()]
            return f"{sum(bool(c['stable']) for c in found)} of {len(found)}"

        drift = lambda d: f"{d['databases'][db]['drift_percent']:+.1f}%"
        lines.append(f"| {label} | {stable(original)} | {stable(reproduction)} | {drift(original)} | {drift(reproduction)} |")
    lines += [
        "",
        "A run is stable when its three measured repeats differ by at most 5% of their median. The drift is "
        "how much the second no-index baseline differs from the first.",
        "",
    ]
    return "\n".join(lines), agree


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare a reproduction of the final session with the report.")
    parser.add_argument("--reproduction", type=Path, default=REPRODUCTION, help="the reproduction's final-session folder")
    parser.add_argument("--out", type=Path, help="the Markdown file to write (default: comparison.md next to it)")
    args = parser.parse_args()
    session = args.reproduction.resolve()
    if not (session / "summary.json").exists():
        manifest = session / "manifest.json"
        done = len(json.loads(manifest.read_text())) - 1 if manifest.exists() else 0
        print(f"The reproduction in {session} has not finished: {done} of {STEPS} steps are done.")
        return 1
    original = json.loads((HERE / "data.json").read_text())
    reproduction = json.loads(json.dumps(collect(session)))
    try:
        where = session.relative_to(ROOT)
    except ValueError:
        where = session
    text, agree = report(original, reproduction, where)
    out = args.out or session.parent / "comparison.md"
    out.write_text(text)
    print(text)
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Times queries whose plans differ between random_page_cost 1.1 and 4.

Decision rule, fixed before measuring: use the value that wins more of the six
workload and index combinations by at least 5%. A tie keeps PostgreSQL's default, 4.
"""
import json
import os
import re
import statistics

from dbopt import indexes
from dbopt.common import BENCHMARKS, connect
from dbopt.indexes import read_statements
from dbopt.runner import _execute, load_workload, result_digest

A, B = "1.1", "4"
TIMEOUT = 300
TPCH_INDEX = ["CREATE INDEX diag_lineitem_part_supp ON lineitem (l_partkey, l_suppkey)"]
WORKLOADS = (
    ("tpch_sf10", TPCH_INDEX, 2),
    ("job", read_statements(BENCHMARKS / "job" / "fkindexes.sql"), 2),
    ("tpch_sf30", TPCH_INDEX, 1),
)


def shape(node):
    children = ",".join(shape(child) for child in node.get("Plans", []))
    return f"{node['Node Type']}:{node.get('Relation Name', '')}:{node.get('Index Name', '')}({children})"


def changed_queries(db, workload):
    os.environ.pop("PGOPTIONS", None)
    shapes = {}
    with connect(db) as conn:
        for value in (A, B):
            conn.execute(f"SET random_page_cost = {value}")
            shapes[value] = {
                q.name: shape(conn.execute("EXPLAIN (FORMAT JSON) " + q.text).fetchone()[0][0]["Plan"])
                for q in workload
            }
    return [q for q in workload if shapes[A][q.name] != shapes[B][q.name]]


def run_pass(db, queries, value, reference):
    os.environ["PGOPTIONS"] = f"-c random_page_cost={value}"
    with connect(db) as conn:
        active = conn.execute("SHOW random_page_cost").fetchone()[0]
    if active != value:
        raise RuntimeError(f"random_page_cost is {active}, expected {value}")
    result = {}
    for query in queries:
        status, seconds, rows, _ = _execute(db, query, TIMEOUT)
        matches = result_digest(rows) == reference.get(query.name) if rows is not None else None
        result[query.name] = {"status": status, "seconds": seconds, "matches": matches}
    os.environ.pop("PGOPTIONS", None)
    return result


def summarize(db, config, queries, passes):
    medians = {A: {}, B: {}}
    timeouts = {A: [], B: []}
    mismatches = []
    for value in (A, B):
        for query in queries:
            samples = [p[query.name] for p in passes[value]]
            ok = [s["seconds"] for s in samples if s["status"] == "ok"]
            if len(ok) == len(samples):
                medians[value][query.name] = statistics.median(ok)
            else:
                timeouts[value].append(query.name)
            if any(s["matches"] is False for s in samples):
                mismatches.append(f"{query.name}@{value}")
    shared = sorted(set(medians[A]) & set(medians[B]))
    total_a = sum(medians[A][q] for q in shared)
    total_b = sum(medians[B][q] for q in shared)
    changes = sorted(shared, key=lambda q: medians[B][q] / max(medians[A][q], 1e-3))
    winner = "tie"
    if total_a <= total_b * 0.95:
        winner = A
    elif total_b <= total_a * 0.95:
        winner = B
    print(
        json.dumps(
            {
                "db": db,
                "config": config,
                "queries_with_changed_plans": len(queries),
                "total_seconds_rpc_1.1": round(total_a, 2),
                "total_seconds_rpc_4": round(total_b, 2),
                "winner": winner,
                "timeouts": timeouts,
                "result_mismatches": mismatches,
                "best_for_rpc_4": [f"{q} {medians[A][q]:.2f}->{medians[B][q]:.2f}s" for q in changes[:3]],
                "worst_for_rpc_4": [f"{q} {medians[A][q]:.2f}->{medians[B][q]:.2f}s" for q in changes[-3:]],
            }
        ),
        flush=True,
    )
    return winner


wins = {A: 0, B: 0, "tie": 0}
for db, candidates, rounds in WORKLOADS:
    reference = json.loads((BENCHMARKS / "reference" / f"{db}.json").read_text())
    workload = load_workload(db)
    indexes.reset(db)
    try:
        for config in ("primary_keys", "with_index"):
            if config == "with_index":
                with connect(db) as conn:
                    for statement in candidates:
                        conn.execute(statement)
            queries = changed_queries(db, workload)
            passes = {A: [], B: []}
            # A-B-B-A order balances cache warmth between the two values.
            for _ in range(rounds):
                for value in (A, B, B, A):
                    passes[value].append(run_pass(db, queries, value, reference))
            wins[summarize(db, config, queries, passes)] += 1
    finally:
        os.environ.pop("PGOPTIONS", None)
        indexes.reset(db)

choice = A if wins[A] > wins[B] else B
print(json.dumps({"wins": wins, "chosen_random_page_cost": choice}), flush=True)

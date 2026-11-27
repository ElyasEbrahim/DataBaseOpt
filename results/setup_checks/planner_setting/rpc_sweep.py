"""Shows which query plans change with random_page_cost. Nothing is executed or built."""
import json
import re

from dbopt.common import BENCHMARKS, connect
from dbopt.indexes import read_statements
from dbopt.runner import load_workload

VALUES = ("1.1", "2", "4")
TPCH_INDEX = ["CREATE INDEX ON lineitem (l_partkey, l_suppkey)"]
CANDIDATES = {
    "tpch_sf10": TPCH_INDEX,
    "tpch_sf30": TPCH_INDEX,
    "job": read_statements(BENCHMARKS / "job" / "fkindexes.sql"),
}


def shape(node):
    children = ",".join(shape(child) for child in node.get("Plans", []))
    index = re.sub(r"^<\d+>", "", node.get("Index Name", ""))
    return f"{node['Node Type']}:{node.get('Relation Name', '')}:{index}({children})"


def plans(conn, queries):
    found = {}
    for query in queries:
        plan = conn.execute("EXPLAIN (FORMAT JSON) " + query.text).fetchone()[0][0]["Plan"]
        found[query.name] = (shape(plan), plan["Total Cost"])
    return found


output = {}
for db, candidates in CANDIDATES.items():
    queries = load_workload(db)
    with connect(db) as conn:
        conn.execute("SELECT hypopg_reset()")
        for config in ("primary_keys", "with_hypothetical_indexes"):
            if config != "primary_keys":
                for statement in candidates:
                    conn.execute("SELECT * FROM hypopg_create_index(%s)", [statement])
            by_value = {}
            for value in VALUES:
                conn.execute(f"SET random_page_cost = {value}")
                by_value[value] = plans(conn, queries)
            base = by_value["1.1"]
            for value in VALUES[1:]:
                changed = [q.name for q in queries if by_value[value][q.name][0] != base[q.name][0]]
                output[f"{db}/{config}/rpc={value}"] = {"plans_changed_vs_1.1": len(changed), "queries": changed}
        conn.execute("SELECT hypopg_reset()")
print(json.dumps(output, indent=1))

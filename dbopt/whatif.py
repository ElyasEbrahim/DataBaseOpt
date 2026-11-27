"""Estimate a hypothetical index's effect with HypoPG, without building it."""
from __future__ import annotations

from .common import connect
from .runner import load_workload


def _plan(conn, text: str) -> dict:
    return conn.execute("EXPLAIN (FORMAT JSON) " + text).fetchone()[0][0]["Plan"]


def _index_names(node: dict) -> set[str]:
    names = {node["Index Name"]} if "Index Name" in node else set()
    for child in node.get("Plans", []):
        names |= _index_names(child)
    return names


def whatif(dbname: str, query_name: str, index_sql: str) -> dict:
    query = load_workload(dbname, {query_name})[0]
    with connect(dbname) as conn:
        conn.execute("SELECT hypopg_reset()")
        before = _plan(conn, query.text)
        oid, name = conn.execute(
            "SELECT indexrelid, indexname FROM hypopg_create_index(%s)", [index_sql]
        ).fetchone()
        size = conn.execute("SELECT hypopg_relation_size(%s)", [oid]).fetchone()[0]
        after = _plan(conn, query.text)
        conn.execute("SELECT hypopg_reset()")
    return {
        "query": query_name,
        "index": index_sql,
        "estimated_cost_before": before["Total Cost"],
        "estimated_cost_after": after["Total Cost"],
        "estimated_index_gb": round(size / 1024**3, 3),
        "planner_uses_index": name in _index_names(after),
    }

"""Separates plan regressions, cache effects, and slow storage for two queries."""
import json
import time

from dbopt import indexes
from dbopt.common import connect
from dbopt.runner import load_workload

INDEX = "CREATE INDEX diag_lineitem_part_supp ON lineitem (l_partkey, l_suppkey)"
CASES = (("tpch_sf10", "q14"), ("tpch_sf30", "q09"))


def nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from nodes(child)


def memory(conn):
    read = "SELECT pg_read_file(%s)"
    current = int(conn.execute(read, ["/sys/fs/cgroup/memory.current"]).fetchone()[0])
    stat = dict(line.split() for line in conn.execute(read, ["/sys/fs/cgroup/memory.stat"]).fetchone()[0].splitlines())
    events = dict(line.split() for line in conn.execute(read, ["/sys/fs/cgroup/memory.events"]).fetchone()[0].splitlines())
    return {
        "memory_gb": round(current / 1024**3, 1),
        "file_cache_gb": round(int(stat["file"]) / 1024**3, 1),
        "oom_kills": int(events["oom_kill"]),
    }


def measure(db, name, config, attempt):
    query = load_workload(db, {name})[0]
    with connect(db) as conn:
        conn.execute("SET statement_timeout = '20min'")
        started = time.perf_counter()
        plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + query.text).fetchone()[0][0]
        seconds = time.perf_counter() - started
        mem = memory(conn)
    root = plan["Plan"]
    tree = list(nodes(root))
    reads = root.get("Shared Read Blocks", 0)
    read_ms = root.get("Shared I/O Read Time", 0.0)
    lineitem_scans = [
        {
            "type": n["Node Type"],
            "index": n.get("Index Name"),
            "loops": n["Actual Loops"],
            "rows_per_loop": n["Actual Rows"],
        }
        for n in tree
        if n.get("Relation Name") == "lineitem"
    ]
    print(
        json.dumps(
            {
                "db": db,
                "query": name,
                "config": config,
                "attempt": attempt,
                "seconds": round(seconds, 2),
                "nested_loops": sum(n["Node Type"] == "Nested Loop" for n in tree),
                "hash_joins": sum(n["Node Type"] == "Hash Join" for n in tree),
                "merge_joins": sum(n["Node Type"] == "Merge Join" for n in tree),
                "shared_hit_blocks": root.get("Shared Hit Blocks", 0),
                "shared_read_blocks": reads,
                "read_time_s_all_workers": round(read_ms / 1000, 2),
                "avg_read_us": round(read_ms * 1000 / reads, 1) if reads else None,
                "temp_read_blocks": root.get("Temp Read Blocks", 0),
                "lineitem_scans": lineitem_scans,
                **mem,
            }
        ),
        flush=True,
    )


for db, name in CASES:
    indexes.reset(db)
    try:
        for attempt in (1, 2):
            measure(db, name, "primary_keys", attempt)
        with connect(db) as conn:
            started = time.perf_counter()
            conn.execute(INDEX)
            print(json.dumps({"db": db, "index_build_seconds": round(time.perf_counter() - started, 1)}), flush=True)
        for attempt in (1, 2):
            measure(db, name, "with_index", attempt)
    finally:
        print(json.dumps({"db": db, "dropped": indexes.reset(db)}), flush=True)

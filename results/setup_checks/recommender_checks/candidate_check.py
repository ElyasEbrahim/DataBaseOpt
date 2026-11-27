"""Checks plan-derived columns against an independent reading of the query text."""
import json
import re
from collections import Counter

from dbopt.candidates import MAX_KEY_BYTES, analyze_workload, held_out_names, tuning_queries
from dbopt.common import connect
from dbopt.runner import load_workload

PREFIX = {"l": "lineitem", "o": "orders", "c": "customer", "p": "part", "ps": "partsupp", "s": "supplier", "n": "nation", "r": "region"}

for db in ("tpch_sf1", "job"):
    queries = tuning_queries(db)
    with connect(db) as conn:
        workload = analyze_workload(conn, queries)

    wrong_table, not_in_text, missing = [], [], []
    for query in queries:
        lowered = query.text.lower()
        found = {(t, c) for t, names in workload.columns[query.name].items() for c in names}
        for table, column in found:
            if not re.search(rf"\b{column}\b", lowered):
                not_in_text.append(f"{query.name}:{table}.{column}")
            if db.startswith("tpch") and PREFIX[column.split("_")[0]] != table:
                wrong_table.append(f"{query.name}:{table}.{column}")
        where = lowered.split(" where ", 1)[1] if " where " in lowered else ""
        if db == "job":
            aliases = dict((a, t) for t, a in re.findall(r"\b([a-z_]+)\s+as\s+([a-z0-9_]+)\b", lowered.split(" where ", 1)[0]))
            expected = {(aliases[a], c) for a, c in re.findall(r"\b([a-z0-9_]+)\.([a-z_]+)\b", where) if a in aliases}
        else:
            known = {column for names in workload.columns[query.name].values() for column in names}
            all_columns = {c for (_, c) in workload.key_bytes}
            expected = {(PREFIX[w.split("_")[0]], w) for w in re.findall(r"\b(?:l|o|c|p|ps|s|n|r)_[a-z]+\b", where) if w.split("_")[0] in PREFIX}
        missing.extend(f"{query.name}:{t}.{c}" for t, c in sorted(expected - found))

    by_table = Counter(index.table for index in workload.singles)
    too_wide = sorted(f"{t}.{c}={b}" for (t, c), b in workload.key_bytes.items() if b > MAX_KEY_BYTES)
    print(
        json.dumps(
            {
                "db": db,
                "tuning_queries": len(queries),
                "held_out": len(held_out_names(load_workload(db))) if db == "job" else 0,
                "single_column_candidates": len(workload.singles),
                "by_table": dict(sorted(by_table.items())),
                "too_wide_to_index": too_wide,
                "attributed_to_wrong_table": wrong_table[:10],
                "not_in_query_text": not_in_text[:10],
                "where_columns_missed": len(missing),
                "missed_examples": missing[:15],
            }
        ),
        flush=True,
    )

"""Finds which query's estimate differs between the search session and a fresh one."""
import json

from dbopt.candidates import Index, analyze_workload, tuning_queries
from dbopt.common import connect
from dbopt.costmodel import WhatIfCosts
from dbopt.indexes import reset
from dbopt.recommend import _after, _build, _drop, next_action

DB = "tpch_sf1"
BUDGET = 408202668
PROBE = Index("partsupp", ("ps_suppkey",))


def shape(node):
    children = ",".join(shape(child) for child in node.get("Plans", []))
    return f"{node['Node Type']}:{node.get('Relation Name', '')}:{node.get('Index Name', '')}({children})"


reset(DB)
names = {}
try:
    with connect(DB) as whatif, connect(DB) as admin:
        workload = analyze_workload(whatif, tuning_queries(DB))
        costs = WhatIfCosts(whatif, workload)
        config = []
        for _ in range(2):
            costs.hide_added_indexes()
            action = next_action(costs, config, BUDGET, set())
            name, size, _s = _build(admin, action.index)
            costs.real_sizes[action.index] = size
            if action.replaces is not None:
                _drop(admin, names.pop(action.replaces))
            names[action.index] = name
            config = _after(config, action)
        costs.hide_added_indexes()
        members = frozenset(config)
        probe_config = members | {PROBE}
        search = {q.name: (costs.query_cost(q, members), costs.query_cost(q, probe_config)) for q in workload.queries}
        cached_keys = sum(1 for key in costs._costs if key[1] == frozenset({PROBE}))

        with connect(DB) as other:
            fresh = WhatIfCosts(other, workload)
            fresh.hide_added_indexes()
            clean = {q.name: (fresh.query_cost(q, members), fresh.query_cost(q, probe_config)) for q in workload.queries}

        print(json.dumps({"search_total": [round(sum(v[0] for v in search.values())), round(sum(v[1] for v in search.values()))], "fresh_total": [round(sum(v[0] for v in clean.values())), round(sum(v[1] for v in clean.values()))], "entries_for_probe_alone": cached_keys}), flush=True)
        for q in workload.queries:
            s, f = search[q.name], clean[q.name]
            if abs(s[0] - f[0]) > 1 or abs(s[1] - f[1]) > 1:
                print(json.dumps({"query": q.name, "search_without_probe": round(s[0]), "search_with_probe": round(s[1]), "fresh_without_probe": round(f[0]), "fresh_with_probe": round(f[1])}), flush=True)
        benefit = {q.name: round(f[0] - f[1]) for q, f in ((q, clean[q.name]) for q in workload.queries) if abs(f[0] - f[1]) > 1}
        print(json.dumps({"queries_where_probe_helps_in_fresh_session": benefit, "columns_seen_for_partsupp": {q: sorted(workload.columns[q].get("partsupp", [])) for q in benefit}}), flush=True)
finally:
    print(json.dumps({"dropped": reset(DB)}), flush=True)

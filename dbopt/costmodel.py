"""Cached PostgreSQL cost estimates for hypothetical index sets."""
from __future__ import annotations

from .candidates import Index, Workload
from .runner import Query


class WhatIfCosts:
    def __init__(self, conn, workload: Workload):
        self.conn = conn
        # Every EXPLAIN must be planned again against the current hypothetical indexes.
        self.conn.prepare_threshold = None
        self.workload = workload
        self.plans = 0
        self.cache_hits = 0
        self.real_sizes: dict[Index, int] = {}
        self._costs: dict[tuple[str, frozenset[Index]], float] = {}
        self._estimated_sizes: dict[Index, int] = {}
        self._live: dict[Index, int] = {}
        self.conn.execute("SELECT hypopg_reset()")

    def hide_added_indexes(self) -> None:
        """Hide built indexes in this session, so estimates stay comparable and cacheable.

        Building or dropping an index invalidates HypoPG's hypothetical indexes on that
        table without any error, so all of them are recreated on demand afterward.
        """
        self.conn.execute("SELECT hypopg_reset()")
        self._live.clear()
        self.conn.execute("SELECT hypopg_unhide_all_indexes()")
        self.conn.execute(
            """
            SELECT hypopg_hide_index(i.indexrelid)
            FROM pg_index i
            JOIN pg_class t ON t.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = 'public'
              AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid)
            """
        )

    def _create(self, index: Index) -> int:
        if index not in self._live:
            self._live[index] = self.conn.execute(
                "SELECT indexrelid FROM hypopg_create_index(%s)", [index.sql]
            ).fetchone()[0]
        return self._live[index]

    def _activate(self, config: frozenset[Index]) -> None:
        for index in [live for live in self._live if live not in config]:
            self.conn.execute("SELECT hypopg_drop_index(%s)", [self._live.pop(index)])
        for index in config:
            self._create(index)

    def size(self, index: Index) -> int:
        """The real size once an index has been built, and HypoPG's estimate before that."""
        if index in self.real_sizes:
            return self.real_sizes[index]
        if index not in self._estimated_sizes:
            oid = self._create(index)
            self._estimated_sizes[index] = self.conn.execute(
                "SELECT hypopg_relation_size(%s)", [oid]
            ).fetchone()[0]
        return self._estimated_sizes[index]

    def query_cost(self, query: Query, config: frozenset[Index]) -> float:
        columns = self.workload.columns[query.name]
        relevant = frozenset(index for index in config if index.columns[0] in columns.get(index.table, ()))
        key = (query.name, relevant)
        if key in self._costs:
            self.cache_hits += 1
            return self._costs[key]
        self._activate(relevant)
        plan = self.conn.execute("EXPLAIN (FORMAT JSON) " + query.text).fetchone()[0][0]["Plan"]
        self.plans += 1
        self._costs[key] = plan["Total Cost"]
        return self._costs[key]

    def workload_cost(self, config: frozenset[Index]) -> float:
        return sum(self.query_cost(query, config) for query in self.workload.queries)

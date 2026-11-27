"""Find the columns a workload could use an index on.

Column names come from the plans PostgreSQL produces, so its own parser has already
resolved aliases, subqueries, and unqualified names.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property

from psycopg import sql

from .runner import Query, load_workload

_STRING = re.compile(r"'(?:[^']|'')*'")
_COLUMN = re.compile(r'"?([a-z_][a-z0-9_]*)"?\."?([a-z_][a-z0-9_]*)"?')
_CONDITIONS = ("Filter", "Index Cond", "Recheck Cond", "Join Filter", "Hash Cond", "Merge Cond")
_KEYS = ("Sort Key", "Presorted Key", "Group Key")

MAX_COLUMNS = 3
# A B-tree entry must fit in about a third of a page, or the build fails.
MAX_KEY_BYTES = 2000


@dataclass(frozen=True, order=True)
class Index:
    table: str
    columns: tuple[str, ...]

    @property
    def sql(self) -> str:
        columns = ", ".join(f'"{column}"' for column in self.columns)
        return f'CREATE INDEX ON "{self.table}" ({columns})'

    def __str__(self) -> str:
        return f"{self.table}({', '.join(self.columns)})"


def _walk(node: dict):
    yield node
    for child in node.get("Plans", []):
        yield from _walk(child)


def plan_columns(plan: dict) -> dict[str, set[str]]:
    """Return the columns used in conditions and sort or group keys, by table."""
    nodes = list(_walk(plan))
    aliases = {node["Alias"]: node["Relation Name"] for node in nodes if "Relation Name" in node}
    found: dict[str, set[str]] = defaultdict(set)
    for node in nodes:
        texts = [node[key] for key in _CONDITIONS if key in node]
        for key in _KEYS:
            texts.extend(node.get(key, []))
        for text in texts:
            for alias, column in _COLUMN.findall(_STRING.sub("''", text)):
                if alias in aliases:
                    found[aliases[alias]].add(column)
    return dict(found)


@dataclass
class Workload:
    queries: list[Query]
    columns: dict[str, dict[str, set[str]]]
    existing: set[tuple[str, tuple[str, ...]]]
    key_bytes: dict[tuple[str, str], int]
    _wider: dict[Index, list[Index]] = field(default_factory=dict, repr=False)

    def _usable(self, index: Index) -> bool:
        width = len(index.columns)
        if any(table == index.table and key[:width] == index.columns for table, key in self.existing):
            return False
        return sum(self.key_bytes[(index.table, column)] for column in index.columns) <= MAX_KEY_BYTES

    @cached_property
    def singles(self) -> list[Index]:
        found = {
            Index(table, (column,))
            for per_query in self.columns.values()
            for table, names in per_query.items()
            for column in names
        }
        return sorted(index for index in found if self._usable(index))

    def extensions(self, index: Index) -> list[Index]:
        """Wider versions of an index, using columns that appear with it in a query."""
        if index not in self._wider:
            options: set[str] = set()
            if len(index.columns) < MAX_COLUMNS:
                for per_query in self.columns.values():
                    available = per_query.get(index.table, set())
                    if set(index.columns) <= available:
                        options |= available - set(index.columns)
            wider = (Index(index.table, index.columns + (column,)) for column in sorted(options))
            self._wider[index] = [candidate for candidate in wider if self._usable(candidate)]
        return self._wider[index]


def analyze_workload(conn, queries: list[Query]) -> Workload:
    known = {
        (table, column): length
        for table, column, length in conn.execute(
            """
            SELECT c.relname::text, a.attname::text, t.typlen
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_type t ON t.oid = a.atttypid
            WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
            """
        ).fetchall()
    }
    columns: dict[str, dict[str, set[str]]] = {}
    needed: dict[str, set[str]] = defaultdict(set)
    for query in queries:
        plan = conn.execute("EXPLAIN (VERBOSE, FORMAT JSON) " + query.text).fetchone()[0][0]["Plan"]
        per_query = {
            table: {column for column in names if (table, column) in known}
            for table, names in plan_columns(plan).items()
        }
        columns[query.name] = per_query
        for table, names in per_query.items():
            needed[table] |= names

    key_bytes: dict[tuple[str, str], int] = {}
    for table, names in needed.items():
        variable = sorted(name for name in names if known[(table, name)] < 0)
        key_bytes.update({(table, name): known[(table, name)] for name in names if known[(table, name)] > 0})
        if variable:
            sizes = sql.SQL(", ").join(
                sql.SQL("max(pg_column_size({}))").format(sql.Identifier(name)) for name in variable
            )
            row = conn.execute(sql.SQL("SELECT {} FROM {}").format(sizes, sql.Identifier(table))).fetchone()
            key_bytes.update({(table, name): value or 0 for name, value in zip(variable, row)})

    existing = {
        (table, tuple(keys))
        for table, keys in conn.execute(
            """
            SELECT t.relname::text, array_agg(a.attname::text ORDER BY k.position)
            FROM pg_index i
            JOIN pg_class t ON t.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, position)
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
            WHERE n.nspname = 'public'
            GROUP BY i.indexrelid, t.relname
            """
        ).fetchall()
    }
    return Workload(queries, columns, existing, key_bytes)


def held_out_names(queries: list[Query]) -> set[str]:
    """The last variant of each JOB template, such as 1d or 2d."""
    last: dict[str, str] = {}
    for query in queries:
        template, variant = query.name[:-1], query.name[-1]
        last[template] = max(last.get(template, ""), variant)
    return {template + variant for template, variant in last.items()}


def tuning_queries(dbname: str) -> list[Query]:
    """The queries a recommender may see. JOB keeps one variant per template unseen."""
    queries = load_workload(dbname)
    if dbname != "job":
        return queries
    held_out = held_out_names(queries)
    return [query for query in queries if query.name not in held_out]

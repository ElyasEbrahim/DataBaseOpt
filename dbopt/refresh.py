"""Insert and delete workloads for measuring index maintenance.

Each round clones about 0.1% of the main tables' rows under new keys, deletes them
again, and vacuums. The TPC-H version follows the size of the refresh functions but
does not use the official refresh data files. JOB has no official update workload,
so its version is our own.
"""
from __future__ import annotations

import json
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

from psycopg import sql

from .common import RESULTS, connect
from .indexes import list_indexes

KEY_OFFSET = 1_000_000_000_000
JOB_KEY_OFFSET = 1_000_000_000
JOB_TABLES = ("cast_info", "movie_info", "movie_keyword", "movie_companies", "movie_info_idx")
ORDER_COLUMNS = (
    "o_custkey, o_orderstatus, o_totalprice, o_orderdate, o_orderpriority, o_clerk, o_shippriority, o_comment"
)
LINE_COLUMNS = (
    "l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, "
    "l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment"
)


class _TpchChanges:
    tables = ("lineitem", "orders")

    def delete(self, conn) -> None:
        conn.execute(f"DELETE FROM lineitem WHERE l_orderkey >= {KEY_OFFSET}")
        conn.execute(f"DELETE FROM orders WHERE o_orderkey >= {KEY_OFFSET}")

    def prepare(self, conn) -> int:
        conn.execute(
            "CREATE TEMP TABLE refresh_keys AS "
            "SELECT o_orderkey FROM orders TABLESAMPLE BERNOULLI (0.1) REPEATABLE (42)"
        )
        conn.execute("ALTER TABLE refresh_keys ADD PRIMARY KEY (o_orderkey)")
        conn.execute("ANALYZE refresh_keys")
        return conn.execute("SELECT count(*) FROM refresh_keys").fetchone()[0]

    def insert(self, conn) -> int:
        orders = conn.execute(
            f"INSERT INTO orders SELECT o_orderkey + {KEY_OFFSET}, {ORDER_COLUMNS} "
            "FROM orders JOIN refresh_keys USING (o_orderkey)"
        ).rowcount
        lines = conn.execute(
            f"INSERT INTO lineitem SELECT l_orderkey + {KEY_OFFSET}, {LINE_COLUMNS} "
            "FROM lineitem JOIN refresh_keys ON l_orderkey = refresh_keys.o_orderkey"
        ).rowcount
        return orders + lines


class _JobChanges:
    tables = JOB_TABLES

    def __init__(self) -> None:
        self.columns: dict[str, list[str]] = {}

    def delete(self, conn) -> None:
        for table in self.tables:
            conn.execute(
                sql.SQL("DELETE FROM {} WHERE id >= {}").format(sql.Identifier(table), sql.Literal(JOB_KEY_OFFSET))
            )

    def prepare(self, conn) -> int:
        sampled = 0
        for table in self.tables:
            keys = sql.Identifier(f"refresh_{table}")
            conn.execute(
                sql.SQL("CREATE TEMP TABLE {} AS SELECT id FROM {} TABLESAMPLE BERNOULLI (0.1) REPEATABLE (42)").format(
                    keys, sql.Identifier(table)
                )
            )
            conn.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (id)").format(keys))
            conn.execute(sql.SQL("ANALYZE {}").format(keys))
            sampled += conn.execute(sql.SQL("SELECT count(*) FROM {}").format(keys)).fetchone()[0]
            rows = conn.execute(
                """
                SELECT attname::text FROM pg_attribute
                WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND attname <> 'id'
                ORDER BY attnum
                """,
                [table],
            ).fetchall()
            self.columns[table] = [row[0] for row in rows]
        return sampled

    def insert(self, conn) -> int:
        inserted = 0
        for table, names in self.columns.items():
            statement = sql.SQL(
                "INSERT INTO {table} (id, {columns}) SELECT t.id + {offset}, {values} "
                "FROM {table} t JOIN {keys} k ON k.id = t.id"
            ).format(
                table=sql.Identifier(table),
                columns=sql.SQL(", ").join(map(sql.Identifier, names)),
                offset=sql.Literal(JOB_KEY_OFFSET),
                values=sql.SQL(", ").join(sql.SQL("t.{}").format(sql.Identifier(name)) for name in names),
                keys=sql.Identifier(f"refresh_{table}"),
            )
            inserted += conn.execute(statement).rowcount
        return inserted


def refresh(dbname: str, label: str, repeat: int) -> Path:
    if dbname.startswith("tpch_sf"):
        changes = _TpchChanges()
    elif dbname == "job" or dbname.startswith("job_"):
        changes = _JobChanges()
    else:
        raise SystemExit("The refresh workload is only defined for TPC-H and JOB databases.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", label):
        raise SystemExit("Labels may only use letters, digits, '_', '-', and '.'.")
    rounds = []
    with connect(dbname) as conn:
        indexes = list_indexes(conn)
        with conn.transaction():
            changes.delete(conn)
        sampled = changes.prepare(conn)
        for number in range(1, repeat + 1):
            started = time.perf_counter()
            with conn.transaction():
                inserted = changes.insert(conn)
            insert_seconds = time.perf_counter() - started
            started = time.perf_counter()
            with conn.transaction():
                changes.delete(conn)
            delete_seconds = time.perf_counter() - started
            started = time.perf_counter()
            # Without INDEX_CLEANUP ON, PostgreSQL can skip index cleanup after small
            # deletes, which would hide the maintenance cost this step measures.
            for table in changes.tables:
                conn.execute(sql.SQL("VACUUM (INDEX_CLEANUP ON) {}").format(sql.Identifier(table)))
            vacuum_seconds = time.perf_counter() - started
            rounds.append(
                {
                    "round": number,
                    "rows_inserted": inserted,
                    "insert_seconds": round(insert_seconds, 3),
                    "delete_seconds": round(delete_seconds, 3),
                    "vacuum_seconds": round(vacuum_seconds, 3),
                }
            )
            print(f"  [{number}/{repeat}] insert {insert_seconds:.2f}s, delete {delete_seconds:.2f}s, vacuum {vacuum_seconds:.2f}s", flush=True)
    report = {
        "database": dbname,
        "label": label,
        "sampled_keys": sampled,
        "added_index_bytes": sum(i["bytes"] for i in indexes if not i["constraint"]),
        "median_insert_seconds": statistics.median(r["insert_seconds"] for r in rounds),
        "median_delete_seconds": statistics.median(r["delete_seconds"] for r in rounds),
        "median_vacuum_seconds": statistics.median(r["vacuum_seconds"] for r in rounds),
        "rounds": rounds,
    }
    out = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}_{dbname}_refresh_{label}"
    out.mkdir(parents=True)
    (out / "refresh.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "rounds"}, indent=2))
    print(f"Results: {out.relative_to(RESULTS.parent)}")
    return out

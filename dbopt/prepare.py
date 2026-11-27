"""Load the databases a reproduction needs, skipping any that a finished load already left.

`./reproduce` runs this before the experiment, so a machine that already has the data loads
nothing, and a new machine generates TPC-H and downloads JOB first.
"""
from __future__ import annotations

import psycopg
from psycopg import sql

from . import job, tpch
from .common import connect, database_exists


def _tables(dbname: str) -> tuple[list[str], str, int]:
    """The tables a finished load creates, and one table's exact row count."""
    if dbname == "job":
        return sorted(job.EXPECTED_ROWS), "title", job.EXPECTED_ROWS["title"]
    # TPC-H fixes ORDERS at 1.5 million rows per scale factor.
    return list(tpch.TABLES), "orders", 1_500_000 * int(dbname.removeprefix("tpch_sf"))


def loaded(dbname: str) -> bool:
    """Whether a load finished: every table has its rows and its planner statistics.

    A load that stopped part way can leave the database without tables, or with tables that
    were never analyzed, which would change the plans.
    """
    if not database_exists(dbname):
        return False
    tables, table, rows = _tables(dbname)
    try:
        with connect(dbname) as conn:
            analyzed = conn.execute(
                "SELECT count(DISTINCT c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_statistic s ON s.starelid = c.oid WHERE n.nspname = 'public' AND c.relname = ANY(%s)",
                [tables],
            ).fetchone()[0]
            count = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
    except psycopg.errors.UndefinedTable:
        return False
    return analyzed == len(tables) and count == rows


def prepare(databases: list[str]) -> None:
    for dbname in databases:
        if dbname != "job" and not dbname.startswith("tpch_sf"):
            raise SystemExit(f"Unknown database {dbname}. Use tpch_sf<scale factor> or job.")
        if loaded(dbname):
            print(f"{dbname} is already loaded.", flush=True)
            continue
        replace = database_exists(dbname)
        if replace:
            print(f"{dbname} exists, but its load did not finish, so it is loaded again.", flush=True)
        if dbname == "job":
            print("Downloading the JOB queries and IMDB data.", flush=True)
            job.fetch()
            job.load(replace)
        else:
            print(f"Generating and loading {dbname}.", flush=True)
            tpch.load(int(dbname.removeprefix("tpch_sf")), replace)

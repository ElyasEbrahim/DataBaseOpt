"""Shared paths and database helpers."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent
BENCHMARKS = ROOT / "benchmarks"
RESULTS = ROOT / "results"
RAW = Path("/raw")
ADMIN_DB = "dbopt"


def connect(dbname: str, autocommit: bool = True) -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ.get("PGHOST", "postgres"),
        user=os.environ.get("PGUSER", "dbopt"),
        dbname=dbname,
        autocommit=autocommit,
    )


def database_exists(dbname: str) -> bool:
    with connect(ADMIN_DB) as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [dbname]).fetchone()
    return row is not None


def drop_database(dbname: str) -> None:
    with connect(ADMIN_DB) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))


def create_database(dbname: str, replace: bool) -> None:
    if database_exists(dbname):
        if not replace:
            raise SystemExit(f"{dbname} already exists. Pass --replace to rebuild it.")
        drop_database(dbname)
    with connect(ADMIN_DB) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
    with connect(dbname) as conn:
        conn.execute("CREATE EXTENSION hypopg")
        conn.execute("CREATE EXTENSION pg_stat_statements")


def finish_load(dbname: str, tables: Iterable[str]) -> None:
    """Set visibility and statistics once so later runs are read-only and comparable."""
    with connect(dbname) as conn:
        for table in tables:
            conn.execute(sql.SQL("VACUUM (ANALYZE) {}").format(sql.Identifier(table)))
        conn.execute("CHECKPOINT")

"""TPC-H data generation, loading, and official-answer checks."""
from __future__ import annotations

import time
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import duckdb
from psycopg import sql

from .common import BENCHMARKS, RAW, connect, create_database, drop_database, finish_load

TABLES = ("region", "nation", "supplier", "customer", "part", "partsupp", "orders", "lineitem")
PRIMARY_KEYS = {
    "region": "r_regionkey",
    "nation": "n_nationkey",
    "supplier": "s_suppkey",
    "customer": "c_custkey",
    "part": "p_partkey",
    "partsupp": "ps_partkey, ps_suppkey",
    "orders": "o_orderkey",
    "lineitem": "l_orderkey, l_linenumber",
}
QUERIES = BENCHMARKS / "tpch" / "queries"
ANSWERS = BENCHMARKS / "tpch" / "answers" / "sf1"
Q11_FRACTION = "0.0001000000"


def export_assets() -> None:
    """Write the 22 queries and the official scale factor 1 answers."""
    QUERIES.mkdir(parents=True, exist_ok=True)
    ANSWERS.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("LOAD tpch")
    for number, text in con.execute("SELECT query_nr, query FROM tpch_queries() ORDER BY 1").fetchall():
        (QUERIES / f"{number:02d}.sql").write_text(text.strip() + "\n")
    answers = con.execute(
        "SELECT query_nr, answer FROM tpch_answers() WHERE scale_factor = 1 ORDER BY 1"
    ).fetchall()
    for number, answer in answers:
        (ANSWERS / f"{number:02d}.csv").write_text(answer)
    print(f"Exported {len(list(QUERIES.glob('*.sql')))} queries and {len(answers)} answers.")


def query_text(path: Path, sf: int) -> str:
    """Return a query, applying the scale-dependent Q11 parameter from the TPC-H spec."""
    text = path.read_text()
    if path.stem == "11":
        if Q11_FRACTION not in text:
            raise RuntimeError("Q11 no longer contains the expected fraction parameter.")
        text = text.replace(Q11_FRACTION, f"{0.0001 / sf:.10f}")
    return text


def load(sf: int, replace: bool = False) -> None:
    dbname = f"tpch_sf{sf}"
    create_database(dbname, replace)
    started = time.perf_counter()
    try:
        generated = _copy_chunks(dbname, sf)
        finish_load(dbname, TABLES)
        _verify(dbname, sf, generated)
    except BaseException:
        drop_database(dbname)
        raise
    print(f"{dbname} loaded and verified in {time.perf_counter() - started:.0f}s", flush=True)


def _copy_chunks(dbname: str, sf: int) -> dict[str, int]:
    """Generate about one scale factor at a time so memory use stays small."""
    chunk_dir = RAW / "tpch" / f"sf{sf}"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunks = max(sf, 1)
    generated = dict.fromkeys(TABLES, 0)
    schema = (BENCHMARKS / "tpch" / "schema.sql").read_text()
    # One transaction lets COPY FREEZE and wal_level=minimal skip most WAL.
    with connect(dbname, autocommit=False) as pg:
        pg.execute(schema)
        for step in range(chunks):
            duck = duckdb.connect()
            duck.execute("LOAD tpch; SET threads = 4; SET memory_limit = '3GB'")
            args = f"sf = {sf}" if chunks == 1 else f"sf = {sf}, children = {chunks}, step = {step}"
            duck.execute(f"CALL dbgen({args})")
            for table in TABLES:
                path = chunk_dir / f"{table}.{step}.csv"
                duck.execute(f"COPY {table} TO '{path}' (FORMAT csv, DELIMITER '|', HEADER false)")
                generated[table] += duck.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                pg.execute(
                    sql.SQL("COPY {} FROM {} WITH (FORMAT csv, DELIMITER '|', FREEZE)").format(
                        sql.Identifier(table), sql.Literal(str(path))
                    )
                )
                path.unlink()
            duck.close()
            print(f"  chunk {step + 1}/{chunks} loaded", flush=True)
        print("  building primary keys", flush=True)
        for table, key in PRIMARY_KEYS.items():
            pg.execute(f"ALTER TABLE {table} ADD PRIMARY KEY ({key})")
        pg.commit()
    return generated


def _verify(dbname: str, sf: int, generated: dict[str, int]) -> None:
    spec = {
        "region": 5,
        "nation": 25,
        "supplier": 10_000 * sf,
        "customer": 150_000 * sf,
        "part": 200_000 * sf,
        "partsupp": 800_000 * sf,
        "orders": 1_500_000 * sf,
    }
    with connect(dbname) as conn:
        for table in TABLES:
            query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            actual = conn.execute(query).fetchone()[0]
            if actual != generated[table] or actual != spec.get(table, actual):
                raise RuntimeError(f"{table}: loaded {actual}, generated {generated[table]}")
            print(f"  {table}: {actual:,} rows", flush=True)


def answer_matches(query: str, rows: list[tuple]) -> bool | None:
    """Compare results with the official answers, or return None when none exist."""
    path = ANSWERS / f"{query.removeprefix('q')}.csv"
    if not path.exists():
        return None
    expected = [line.split("|") for line in path.read_text().splitlines()[1:]]
    if len(expected) != len(rows):
        return False
    return all(
        len(row) == len(want) and all(_cell_matches(cell, text) for cell, text in zip(row, want))
        for row, want in zip(rows, expected)
    )


def _cell_matches(actual: object, expected: str) -> bool:
    if actual is None:
        return expected in ("", "NULL")
    if isinstance(actual, date):
        return actual.isoformat() == expected
    if isinstance(actual, (Decimal, float, int)):
        try:
            got, want = Decimal(str(actual)), Decimal(expected)
        except InvalidOperation:
            return False
        decimals = max(-want.as_tuple().exponent, 0)
        rounding = Decimal(1).scaleb(-decimals) if decimals else Decimal(0)
        return abs(got - want) <= max(rounding, abs(want) * Decimal("1e-12"))
    return str(actual).rstrip() == expected.rstrip()

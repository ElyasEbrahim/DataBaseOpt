"""Manage the index configuration under test."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from psycopg import sql

from .common import RESULTS, connect

CREATE_INDEX = re.compile(r"^CREATE\s+(UNIQUE\s+)?INDEX\b", re.IGNORECASE)


def list_indexes(conn) -> list[dict]:
    rows = conn.execute(
        """
        SELECT idx.relname, tbl.relname, pg_get_indexdef(i.indexrelid),
               pg_relation_size(i.indexrelid),
               EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid)
        FROM pg_index i
        JOIN pg_class idx ON idx.oid = i.indexrelid
        JOIN pg_class tbl ON tbl.oid = i.indrelid
        JOIN pg_namespace ns ON ns.oid = tbl.relnamespace
        WHERE ns.nspname = 'public'
        ORDER BY tbl.relname, idx.relname
        """
    ).fetchall()
    return [
        {"name": r[0], "table": r[1], "definition": r[2], "bytes": r[3], "constraint": r[4]}
        for r in rows
    ]


def show(dbname: str) -> None:
    with connect(dbname) as conn:
        indexes = list_indexes(conn)
    for index in indexes:
        kind = "constraint" if index["constraint"] else "added"
        print(f"{index['bytes'] / 1024**3:8.3f} GB  {kind:10}  {index['definition']}")
    added = sum(i["bytes"] for i in indexes if not i["constraint"])
    print(f"Added index storage: {added / 1024**3:.3f} GB")


def reset(dbname: str) -> list[str]:
    """Drop every index that does not back a constraint."""
    with connect(dbname) as conn:
        names = [i["name"] for i in list_indexes(conn) if not i["constraint"]]
        for name in names:
            conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(name)))
    return names


def read_statements(path: Path) -> list[str]:
    lines = [line for line in path.read_text().splitlines() if not line.lstrip().startswith("--")]
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    for statement in statements:
        if not CREATE_INDEX.match(statement):
            raise SystemExit(f"{path} may only contain CREATE INDEX statements: {statement[:60]}")
    return statements


def apply(dbname: str, path: Path) -> Path:
    """Replace the added indexes with a configuration and record its build cost."""
    statements = read_statements(path)
    dropped = reset(dbname)
    built = []
    with connect(dbname) as conn:
        for statement in statements:
            before = {i["name"] for i in list_indexes(conn)}
            started = time.perf_counter()
            conn.execute(statement)
            seconds = time.perf_counter() - started
            for index in list_indexes(conn):
                if index["name"] not in before:
                    built.append({**index, "build_seconds": round(seconds, 3)})
                    print(f"  {index['name']}: {seconds:.1f}s, {index['bytes'] / 1024**3:.3f} GB", flush=True)
    total_seconds = sum(i["build_seconds"] for i in built)
    total_bytes = sum(i["bytes"] for i in built)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = RESULTS / f"{stamp}_{dbname}_indexes_{path.stem}"
    out.mkdir(parents=True)
    report = {
        "database": dbname,
        "config": path.name,
        "dropped_before_build": dropped,
        "indexes": built,
        "build_seconds": round(total_seconds, 3),
        "index_bytes": total_bytes,
    }
    (out / "build.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"Built {len(built)} indexes in {total_seconds:.1f}s, {total_bytes / 1024**3:.3f} GB")
    return out

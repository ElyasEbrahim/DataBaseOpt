"""Join Order Benchmark download and loading."""
from __future__ import annotations

import hashlib
import json
import re
import tarfile
import time
import urllib.request
from pathlib import Path

from psycopg import sql

from .common import BENCHMARKS, RAW, connect, create_database, drop_database, finish_load

JOB_COMMIT = "a39603662e023e449cb2121997a5034df9e02ebf"
SOURCE_URL = f"https://github.com/gregrahn/join-order-benchmark/archive/{JOB_COMMIT}.tar.gz"
IMDB_URL = "https://event.cwi.nl/da/job/imdb.tgz"
IMDB_BYTES = 1_263_193_115
JOB_DIR = BENCHMARKS / "job"
QUERY_DIR = JOB_DIR / "queries"
CSV_DIR = RAW / "job" / "imdb"
DOWNLOADS = RAW / "job" / "download"
QUERY_FILE = re.compile(r"\d+[a-z]\.sql")
WRITE_WORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|copy|grant|revoke|call|do|set)\b", re.IGNORECASE
)
EXPECTED_ROWS = {
    "aka_name": 901_343,
    "aka_title": 361_472,
    "cast_info": 36_244_344,
    "char_name": 3_140_339,
    "comp_cast_type": 4,
    "company_name": 234_997,
    "company_type": 4,
    "complete_cast": 135_086,
    "info_type": 113,
    "keyword": 134_170,
    "kind_type": 7,
    "link_type": 18,
    "movie_companies": 2_609_129,
    "movie_info": 14_835_720,
    "movie_info_idx": 1_380_035,
    "movie_keyword": 4_523_930,
    "movie_link": 29_997,
    "name": 4_167_491,
    "person_info": 2_963_664,
    "role_type": 12,
    "title": 2_528_312,
}


def fetch() -> None:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    _fetch_sql()
    _fetch_imdb()


def _download(url: str, target: Path) -> str:
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120) as response, target.open("wb") as out:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def _strip_strings(text: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", text)


def _check_query(name: str, text: str) -> None:
    code = _strip_strings(text).strip().rstrip(";")
    if not code.lower().startswith("select") or ";" in code or WRITE_WORDS.search(code):
        raise RuntimeError(f"{name} is not a single read-only SELECT.")


def _fetch_sql() -> None:
    archive = DOWNLOADS / "job-src.tar.gz"
    _download(SOURCE_URL, archive)
    QUERY_DIR.mkdir(parents=True, exist_ok=True)
    count = 0
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            parts = Path(member.name).parts
            if not member.isfile() or len(parts) != 2:
                continue
            name = parts[1]
            if QUERY_FILE.fullmatch(name):
                text = tar.extractfile(member).read().decode()
                _check_query(name, text)
                (QUERY_DIR / name).write_text(text)
                count += 1
            elif name in ("schema.sql", "fkindexes.sql"):
                (JOB_DIR / name).write_bytes(tar.extractfile(member).read())
    archive.unlink()
    if count != 113:
        raise RuntimeError(f"Expected 113 JOB queries, found {count}.")
    print(f"Saved {count} JOB queries from commit {JOB_COMMIT}.", flush=True)


def _fetch_imdb() -> None:
    archive = DOWNLOADS / "imdb.tgz"
    print("Downloading IMDB data (1.26 GB)", flush=True)
    checksum = _download(IMDB_URL, archive)
    if archive.stat().st_size != IMDB_BYTES:
        raise RuntimeError(f"Unexpected IMDB archive size: {archive.stat().st_size}")
    CSV_DIR.mkdir(parents=True, exist_ok=True)
    count = 0
    with tarfile.open(archive) as tar:
        for member in tar:
            name = Path(member.name).name
            if member.isfile() and name.removesuffix(".csv") in EXPECTED_ROWS and name.endswith(".csv"):
                with tar.extractfile(member) as source, (CSV_DIR / name).open("wb") as target:
                    while chunk := source.read(1024 * 1024):
                        target.write(chunk)
                count += 1
    archive.unlink()
    if count != len(EXPECTED_ROWS):
        raise RuntimeError(f"Expected {len(EXPECTED_ROWS)} IMDB tables, found {count}.")
    sources = {"job_commit": JOB_COMMIT, "imdb_url": IMDB_URL, "imdb_bytes": IMDB_BYTES, "imdb_sha256": checksum}
    (JOB_DIR / "SOURCES.json").write_text(json.dumps(sources, indent=2) + "\n")
    print(f"Extracted {count} IMDB tables. sha256={checksum}", flush=True)


def _schema() -> tuple[str, list[str]]:
    text = (JOB_DIR / "schema.sql").read_text()
    statements = [s.strip() for s in text.split(";") if s.strip()]
    tables = []
    for statement in statements:
        match = re.match(r"CREATE\s+TABLE\s+(\w+)\s*\(", statement, re.IGNORECASE)
        if not match:
            raise RuntimeError(f"Unexpected statement in JOB schema: {statement[:60]}")
        tables.append(match[1])
    if set(tables) != set(EXPECTED_ROWS):
        raise RuntimeError("JOB schema tables do not match the expected table list.")
    return re.sub(r"\s+PRIMARY\s+KEY", "", text, flags=re.IGNORECASE), tables


def load(replace: bool = False) -> None:
    schema, tables = _schema()
    create_database("job", replace)
    started = time.perf_counter()
    try:
        with connect("job", autocommit=False) as pg:
            pg.execute(schema)
            for table in tables:
                pg.execute(
                    sql.SQL("COPY {} FROM {} WITH (FORMAT csv, ESCAPE '\\', FREEZE)").format(
                        sql.Identifier(table), sql.Literal(str(CSV_DIR / f"{table}.csv"))
                    )
                )
                print(f"  {table} loaded", flush=True)
            print("  building primary keys", flush=True)
            for table in tables:
                pg.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (id)").format(sql.Identifier(table)))
            pg.commit()
        finish_load("job", tables)
    except BaseException:
        drop_database("job")
        raise
    with connect("job") as conn:
        for table in tables:
            actual = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
            if actual != EXPECTED_ROWS[table]:
                raise SystemExit(f"{table}: loaded {actual:,}, expected {EXPECTED_ROWS[table]:,}")
    print(f"job loaded and verified in {time.perf_counter() - started:.0f}s", flush=True)

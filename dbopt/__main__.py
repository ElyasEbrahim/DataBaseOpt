"""Command-line entry point. Use it through ./bench <command>."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("export-tpch", help="write TPC-H queries and official SF1 answers")

    load_tpch = commands.add_parser("load-tpch", help="generate and load a TPC-H database")
    load_tpch.add_argument("--sf", type=int, required=True)
    load_tpch.add_argument("--replace", action="store_true")

    commands.add_parser("fetch-job", help="download JOB queries and IMDB data")

    load_job = commands.add_parser("load-job", help="load the JOB database")
    load_job.add_argument("--replace", action="store_true")

    commands.add_parser("status", help="show limits, settings, and database sizes")

    indexes = commands.add_parser("indexes", help="list, reset, or apply added indexes")
    indexes.add_argument("action", choices=["list", "reset", "apply"])
    indexes.add_argument("--db", required=True)
    indexes.add_argument("--file", type=Path, help="SQL file of CREATE INDEX statements")

    run = commands.add_parser("run", help="run a workload")
    run.add_argument("--db", required=True)
    run.add_argument("--label", required=True)
    run.add_argument("--repeat", type=int, default=3, help="measured repeats")
    run.add_argument("--warmup", type=int, default=1, help="repeats run first and left out of timings")
    run.add_argument("--timeout", type=int, default=600, help="seconds per query")
    run.add_argument("--queries", help="comma-separated names, for example q01,q17 or 1a,2b")
    run.add_argument("--save-reference", action="store_true")

    compare = commands.add_parser("compare", help="compare two result folders")
    compare.add_argument("baseline")
    compare.add_argument("candidate")

    refresh = commands.add_parser("refresh", help="measure insert, delete, and vacuum cost")
    refresh.add_argument("--db", required=True)
    refresh.add_argument("--label", required=True)
    refresh.add_argument("--repeat", type=int, default=3)

    whatif = commands.add_parser("whatif", help="estimate one hypothetical index with HypoPG")
    whatif.add_argument("--db", required=True)
    whatif.add_argument("--query", required=True)
    whatif.add_argument("--index", required=True, help="a CREATE INDEX statement")

    recommend = commands.add_parser("recommend", help="choose indexes under a storage budget")
    recommend.add_argument("--db", required=True)
    recommend.add_argument("--method", choices=["greedy", "sized", "feedback"], required=True)
    recommend.add_argument("--budget-percent", type=float, required=True, help="share of the database size")

    experiment = commands.add_parser("experiment", help="compare recommenders across storage budgets")
    experiment.add_argument("--name", required=True)
    experiment.add_argument("--db", nargs="+", required=True)
    experiment.add_argument("--budgets", type=float, nargs="+", default=[10.0, 25.0, 50.0])
    experiment.add_argument("--methods", nargs="+", choices=["greedy", "feedback"], default=["greedy", "feedback"])
    experiment.add_argument("--timeout", type=int, default=300, help="seconds per query")

    remeasure = commands.add_parser("remeasure", help="time results that missed the stability limit again")
    remeasure.add_argument("--name", required=True, help="the finished experiment")

    third_pass = commands.add_parser("third-pass", help="repeat the steps that overlapped other applications")
    third_pass.add_argument("--name", required=True, help="the finished experiment")

    one_session = commands.add_parser("one-session", help="time every configuration again in one session")
    one_session.add_argument("--name", required=True, help="the finished experiment")

    final = commands.add_parser("final-session", help="recommend and time everything again in one session")
    final.add_argument("--name", required=True, help="the experiment folder to write into")

    rehearsal = commands.add_parser("final-session-rehearsal", help="check the final-session path on SF1")
    rehearsal.add_argument("--name", default="session-smoke", help="the experiment folder to write into")

    prepare = commands.add_parser("prepare", help="load the databases that are not loaded yet")
    prepare.add_argument("--db", nargs="+", required=True)
    return parser


def status() -> None:
    from .common import ADMIN_DB, connect
    from .runner import environment

    with connect(ADMIN_DB) as conn:
        print(json.dumps(environment(conn), indent=2))
        rows = conn.execute(
            "SELECT datname, pg_database_size(datname) FROM pg_database "
            "WHERE datname LIKE 'tpch_%' OR datname = 'job' ORDER BY 1"
        ).fetchall()
    for name, size in rows:
        print(f"{name}: {size / 1024**3:.2f} GB")


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "export-tpch":
        from . import tpch

        tpch.export_assets()
    elif args.command == "load-tpch":
        from . import tpch

        tpch.load(args.sf, args.replace)
    elif args.command == "fetch-job":
        from . import job

        job.fetch()
    elif args.command == "load-job":
        from . import job

        job.load(args.replace)
    elif args.command == "status":
        status()
    elif args.command == "indexes":
        from . import indexes

        if args.action == "list":
            indexes.show(args.db)
        elif args.action == "reset":
            print(f"Dropped: {indexes.reset(args.db)}")
        else:
            if args.file is None:
                raise SystemExit("indexes apply needs --file.")
            indexes.apply(args.db, args.file)
    elif args.command == "run":
        from .runner import run

        only = {name.strip() for name in args.queries.split(",")} if args.queries else None
        return run(args.db, args.label, args.repeat, args.timeout, only, args.save_reference, args.warmup)
    elif args.command == "compare":
        from .runner import compare

        return compare(args.baseline, args.candidate)
    elif args.command == "refresh":
        from .refresh import refresh

        refresh(args.db, args.label, args.repeat)
    elif args.command == "whatif":
        from .whatif import whatif

        print(json.dumps(whatif(args.db, args.query, args.index), indent=2))
    elif args.command == "recommend":
        from .recommend import recommend

        recommend(args.db, args.method, args.budget_percent)
    elif args.command == "experiment":
        from .experiment import run_experiment

        run_experiment(args.name, args.db, args.budgets, args.methods, args.timeout)
    elif args.command == "remeasure":
        from .experiment import remeasure

        remeasure(args.name)
    elif args.command == "third-pass":
        from .experiment import third_pass

        third_pass(args.name)
    elif args.command == "one-session":
        from .experiment import one_session

        one_session(args.name)
    elif args.command == "final-session":
        from .session import final_session

        final_session(args.name)
    elif args.command == "final-session-rehearsal":
        from .session import rehearse

        rehearse(args.name)
    elif args.command == "prepare":
        from .prepare import prepare

        prepare(args.db)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

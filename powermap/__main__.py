"""Command line entry point.

    python -m powermap load --industry defense --cycle 2024
    python -m powermap export --cycle 2024
    python -m powermap stats
"""
from __future__ import annotations

import argparse
from pathlib import Path

from . import db, export
from .loaders import congress, fec, fec_bulk, lda, sec, seed, usaspending

SEEDS = Path(__file__).resolve().parent.parent / "seeds"


def cmd_load(args) -> None:
    con = db.connect(args.db)
    companies = seed.load(con, SEEDS / f"{args.industry}_companies.csv", args.industry)
    if args.only:
        companies = [c for c in companies if args.only.lower() in c["name"].lower()]
    sources = set(args.sources.split(","))
    if "fec" in sources:
        print("fec bulk:", fec_bulk.load(con, companies, args.cycle))
    if "congress" in sources:
        print("congress:", congress.load(con))
    if "fec_sponsors" in sources:
        print("leadership PAC sponsors:", fec.load_leadership_sponsors(con))
    for c in companies:
        print(f"== {c['name']}")
        if "sec" in sources:
            print("   sec:", sec.load_company(con, c))
        if "fec_people" in sources:
            print("   fec executives:", fec.load_exec_gifts(con, c, args.cycle, max_pages=args.max_pages))
        if "lda" in sources:
            for year in (args.cycle - 1, args.cycle):
                print(f"   lda {year}:", lda.load_company(con, c, year, max_pages=args.max_pages))
        if "usaspending" in sources:
            for fy in (args.cycle - 1, args.cycle):
                print(f"   usaspending FY{fy}:", usaspending.load_company(con, c, fy, max_pages=min(args.max_pages, 5)))
    con.close()


def cmd_export(args) -> None:
    con = db.connect(args.db)
    print(export.write(con, Path(args.out), None, args.min_amount, Path(args.html) if args.html else None))


def cmd_stats(args) -> None:
    con = db.connect(args.db)
    print(con.execute("SELECT kind, count(*) FROM entities GROUP BY 1 ORDER BY 2 DESC").fetchall())
    print(con.execute("SELECT source, kind, count(*), round(sum(amount)) FROM edges GROUP BY 1, 2 ORDER BY 1, 3 DESC").fetchall())


def main() -> None:
    p = argparse.ArgumentParser(prog="powermap")
    p.add_argument("--db", default=str(db.DEFAULT_DB))
    sub = p.add_subparsers(required=True)

    l = sub.add_parser("load", help="pull filings for an industry seed list")
    l.add_argument("--industry", default="defense")
    l.add_argument("--cycle", type=int, default=2024, help="FEC two-year cycle; also loads the year before for LDA and USAspending")
    l.add_argument("--sources", default="fec,lda,usaspending,sec,congress",
                   help="comma list of fec (bulk files, no key), fec_people (executives' donations; needs FEC_API_KEY), "
                        "fec_sponsors (who runs each leadership PAC; needs FEC_API_KEY), "
                        "lda, usaspending, sec (company profiles from EDGAR), congress (members' committee seats)")
    l.add_argument("--only", help="load only companies whose name contains this text")
    l.add_argument("--max-pages", type=int, default=20)
    l.set_defaults(func=cmd_load)

    e = sub.add_parser("export", help="write web/graph.json")
    e.add_argument("--out", default="web/graph.json")
    e.add_argument("--min-amount", type=float, default=0)
    e.add_argument("--html", help="also write a single self-contained HTML file (viewer + data) here")
    e.set_defaults(func=cmd_export)

    s = sub.add_parser("stats")
    s.set_defaults(func=cmd_stats)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

"""Load the hand-made industry seed list (companies + known foreign parents)."""
from __future__ import annotations

import csv
from pathlib import Path

from ..db import add_edge, slug, upsert_entity


def company_id(name: str) -> str:
    return f"company:{slug(name)}"


def load(con, path: Path, industry: str) -> list[dict]:
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
    for r in rows:
        cid = company_id(r["name"])
        upsert_entity(con, cid, "company", r["name"], industry,
                      ticker=r.get("ticker"), search_name=r["search_name"], notes=r.get("notes"))
        if r.get("foreign_parent"):
            pid = company_id(r["foreign_parent"])
            upsert_entity(con, pid, "foreign_entity", r["foreign_parent"], industry, country=r.get("parent_country"))
            add_edge(con, pid, cid, "foreign_owner", source="seed", source_ref=str(path),
                     confidence=0.9, note="from seed list; verify against EDGAR / LDA foreign-entity disclosures")
        r["id"] = cid
    return rows

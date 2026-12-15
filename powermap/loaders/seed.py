"""Load the hand-made industry seed list (companies + known foreign parents)."""
from __future__ import annotations

import csv
import re
from pathlib import Path

from ..db import add_edge, slug, upsert_entity


def company_id(name: str) -> str:
    return f"company:{slug(name)}"


def load(con, path: Path, industry: str) -> list[dict]:
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
    profiles = {}
    ppath = Path(path).with_name(Path(path).name.replace("_companies", "_profiles"))
    if ppath.exists():  # hand-written "who they are" summaries, each with a source to check
        profiles = {p["name"]: p for p in csv.DictReader(open(ppath, newline="", encoding="utf-8"))}
    for r in rows:
        cid = company_id(r["name"])
        prof = profiles.get(r["name"], {})
        upsert_entity(con, cid, "company", r["name"], industry,
                      ticker=r.get("ticker"), search_name=r["search_name"], notes=r.get("notes"),
                      summary=prof.get("summary"), summary_source=prof.get("source"))
        if r.get("foreign_parent"):
            pid = company_id(r["foreign_parent"])
            pprof = profiles.get(r["foreign_parent"], {})
            upsert_entity(con, pid, "foreign_entity", r["foreign_parent"], industry, country=r.get("parent_country"),
                          summary=pprof.get("summary"), summary_source=pprof.get("source"))
            add_edge(con, pid, cid, "foreign_owner", source="seed", source_ref=pprof.get("source") or "seed list",
                     confidence=0.9, note="from seed list; verify against EDGAR / LDA foreign-entity disclosures")
        r["id"] = cid
        r["alias_list"] = [a.strip().upper() for a in (r.get("aliases") or r["search_name"]).split(";") if a.strip()]
        r["exclude_list"] = [a.strip().upper() for a in (r.get("exclude") or "").split(";") if a.strip()]
    return rows


def matches(company: dict, name: str | None) -> bool:
    """True if a filed name (LDA client, FEC connected org, ...) belongs to this seed company.

    An alias must appear as whole words, and no exclude term may appear.
    """
    text = " ".join(re.sub(r"[^A-Z0-9&-]+", " ", (name or "").upper()).split())
    aliases = company.get("alias_list") or [company["search_name"].upper()]
    if any(x in text for x in company.get("exclude_list") or []):
        return False
    return any(re.search(rf"(?<![A-Z0-9]){re.escape(' '.join(re.sub(r'[^A-Z0-9&-]+', ' ', a).split()))}(?![A-Z0-9])", text)
               for a in aliases)

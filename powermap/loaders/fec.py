"""FEC loader (OpenFEC API, https://api.open.fec.gov/developers/).

For each seed company:
  1. find its PACs (committee search by name, PAC committee types only),
  2. load each PAC's disbursements to other committees for the cycle,
  3. resolve recipient candidate committees to candidates,
  4. optionally load large individual contributions from people who list the
     company as employer and an executive-type occupation.

Needs an api.data.gov key in FEC_API_KEY (DEMO_KEY works for small tests).
"""
from __future__ import annotations

import os
import re

from .. import http
from ..db import add_edge, save_raw, slug, upsert_entity

BASE = "https://api.open.fec.gov/v1"
PAC_TYPES = {"N", "Q", "O", "U", "V", "W"}  # PACs, super PACs, hybrid PACs
CANDIDATE_TYPES = {"H", "S", "P"}
EXEC_RE = re.compile(r"\b(CEO|CFO|COO|CTO|CHIEF|PRESIDENT|EXECUTIVE|EXEC|VICE PRESIDENT|VP|SVP|EVP|CHAIRMAN|DIRECTOR|GENERAL COUNSEL)\b")
_cand_cache: dict[str, list[dict]] = {}


def _key() -> str:
    return os.environ.get("FEC_API_KEY", "DEMO_KEY")


def _get(con, path: str, **params):
    params["api_key"] = _key()
    body = http.get(f"{BASE}{path}", params=params, min_interval=1.0 if _key() == "DEMO_KEY" else 0.1)
    save_raw(con, "fec", path + "?" + "&".join(f"{k}={v}" for k, v in params.items() if k != "api_key"), body)
    return body


def _paged(con, path: str, max_pages: int, **params):
    """OpenFEC schedules use keyset pagination via pagination.last_indexes."""
    params.setdefault("per_page", 100)
    for _ in range(max_pages):
        body = _get(con, path, **params)
        yield from body.get("results", [])
        last = (body.get("pagination") or {}).get("last_indexes")
        if not last or not body.get("results"):
            return
        params.update(last)


def committee_entity(con, c: dict) -> str:
    cid = f"fec_committee:{c['committee_id']}"
    upsert_entity(con, cid, "committee", c.get("name") or c["committee_id"],
                  fec_id=c["committee_id"], committee_type=c.get("committee_type"),
                  designation=c.get("designation"), party=c.get("party"), state=c.get("state"),
                  treasurer=c.get("treasurer_name"))
    return cid


def find_pacs(con, search_name: str) -> list[dict]:
    body = _get(con, "/committees/", q=search_name, per_page=100)
    out = []
    for c in body.get("results", []):
        if c.get("committee_type") in PAC_TYPES and search_name.split()[0] in (c.get("name") or "").upper():
            out.append(c)
    return out


def candidates_for(con, committee_id: str) -> list[dict]:
    if committee_id not in _cand_cache:
        body = _get(con, f"/committee/{committee_id}/candidates/")
        _cand_cache[committee_id] = body.get("results", [])
    return _cand_cache[committee_id]


def candidate_entity(con, cand: dict) -> str:
    cid = f"fec_candidate:{cand['candidate_id']}"
    upsert_entity(con, cid, "candidate", cand.get("name") or cand["candidate_id"],
                  fec_id=cand["candidate_id"], party=cand.get("party"), office=cand.get("office"),
                  state=cand.get("state"), district=cand.get("district"))
    return cid


def load_company(con, company: dict, cycle: int, *, max_pages: int = 20, individuals: bool = True) -> dict:
    stats = {"pacs": 0, "pac_gifts": 0, "exec_gifts": 0}
    for pac in find_pacs(con, company["search_name"]):
        pac_id = committee_entity(con, pac)
        add_edge(con, company["id"], pac_id, "sponsors_pac", source="fec",
                 source_ref=f"https://www.fec.gov/data/committee/{pac['committee_id']}/", confidence=0.8,
                 note="matched by committee name; confirm connected organization on Form 1")
        stats["pacs"] += 1
        for d in _paged(con, "/schedules/schedule_b/", max_pages, committee_id=pac["committee_id"],
                        two_year_transaction_period=cycle):
            rid = d.get("recipient_committee_id")
            if not rid or not d.get("disbursement_amount"):
                continue
            rc = d.get("recipient_committee") or {"committee_id": rid, "name": d.get("recipient_name")}
            rc.setdefault("committee_id", rid)
            dst = committee_entity(con, rc)
            add_edge(con, pac_id, dst, "contributes", source="fec", source_ref=str(d.get("sub_id")),
                     amount=d["disbursement_amount"], date=(d.get("disbursement_date") or "")[:10] or None,
                     cycle=cycle, description=d.get("disbursement_description"))
            stats["pac_gifts"] += 1
            if rc.get("committee_type") in CANDIDATE_TYPES:
                for cand in candidates_for(con, rid):
                    add_edge(con, dst, candidate_entity(con, cand), "committee_of", source="fec",
                             source_ref=f"https://www.fec.gov/data/candidate/{cand['candidate_id']}/")
        if individuals:
            stats["exec_gifts"] += load_exec_gifts(con, company, cycle, max_pages=max_pages)
    return stats


def load_exec_gifts(con, company: dict, cycle: int, *, max_pages: int = 20, min_amount: int = 1000) -> int:
    n = 0
    for r in _paged(con, "/schedules/schedule_a/", max_pages, contributor_employer=company["search_name"],
                    two_year_transaction_period=cycle, min_amount=min_amount, is_individual="true"):
        occ = (r.get("contributor_occupation") or "").upper()
        if not EXEC_RE.search(occ):
            continue
        name = r.get("contributor_name") or "UNKNOWN"
        pid = f"person:{slug(name)}:{slug(company['search_name'])}"
        upsert_entity(con, pid, "person", name.title(), employer=r.get("contributor_employer"),
                      occupation=r.get("contributor_occupation"), state=r.get("contributor_state"))
        add_edge(con, pid, company["id"], "employed_by", source="fec", source_ref=str(r.get("sub_id")),
                 confidence=0.7, note="self-reported employer on a contribution")
        com = r.get("committee") or {"committee_id": r.get("committee_id"), "name": r.get("committee_name")}
        if not com.get("committee_id"):
            continue
        add_edge(con, pid, committee_entity(con, com), "contributes", source="fec", source_ref=str(r.get("sub_id")),
                 amount=r.get("contribution_receipt_amount"),
                 date=(r.get("contribution_receipt_date") or "")[:10] or None, cycle=cycle)
        n += 1
    return n


def load_leadership_sponsors(con) -> int:
    """Link each leadership PAC already in the database to the member of Congress who sponsors it.

    The bulk committee file does not name sponsors; the API's committee record does
    (sponsor_candidate_ids). Needs FEC_API_KEY: about two calls per leadership PAC.
    """
    rows = con.execute("""SELECT id, json_extract_string(attrs, '$.fec_id') FROM entities
                          WHERE kind = 'committee' AND json_extract_string(attrs, '$.designation') = 'D'""").fetchall()
    n = 0
    for eid, cmte_id in rows:
        if con.execute("SELECT 1 FROM edges WHERE dst = ? AND kind = 'sponsors_leadership_pac'", [eid]).fetchone():
            continue
        res = (_get(con, f"/committee/{cmte_id}/").get("results") or [{}])[0]
        for cand_id in res.get("sponsor_candidate_ids") or []:
            cand = (_get(con, f"/candidate/{cand_id}/").get("results") or [{"candidate_id": cand_id}])[0]
            add_edge(con, candidate_entity(con, cand), eid, "sponsors_leadership_pac", source="fec",
                     source_ref=f"https://www.fec.gov/data/committee/{cmte_id}/")
            n += 1
    return n

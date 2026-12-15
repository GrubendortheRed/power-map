"""Federal contracts loader (USAspending API v2, https://api.usaspending.gov/).

For each seed company and federal fiscal year (Oct 1 - Sep 30):
  * contract obligations made in that year, broken down by awarding sub-agency
    (Navy, Air Force, Army, NASA ...) -> agency -awarded_contract-> company edges.
    These are dollars obligated during the year, not lifetime contract values,
    so two years can be added together.
  * which recipient names the search matched (USAspending's text search also
    matches the parent company), kept on the company for checking.
  * the largest awards active that year (lifetime value), kept on the company.
No key needed.
"""
from __future__ import annotations

import json

from .. import http
from ..db import add_edge, save_raw, slug, upsert_entity

API = "https://api.usaspending.gov/api/v2"
CONTRACTS = ["A", "B", "C", "D"]
AWARD_FIELDS = ["Award ID", "Recipient Name", "Award Amount", "Awarding Agency", "Awarding Sub Agency",
                "Start Date", "End Date", "Description", "generated_internal_id"]


def _filters(recipient: list[str], fiscal_year: int) -> dict:
    return {
        "award_type_codes": CONTRACTS,
        "recipient_search_text": recipient,  # list of names, OR-ed; also matches each recipient's parent
        "time_period": [{"start_date": f"{fiscal_year - 1}-10-01", "end_date": f"{fiscal_year}-09-30"}],
    }


def _category(con, category: str, recipient: list[str], fiscal_year: int, limit: int = 100) -> list[dict]:
    body = {"filters": _filters(recipient, fiscal_year), "limit": limit, "page": 1}
    resp = http.post(f"{API}/search/spending_by_category/{category}/", json=body, min_interval=0.3)
    save_raw(con, "usaspending", f"{category} {recipient} FY{fiscal_year}", resp)
    return resp.get("results", [])


def top_awards(con, recipient: list[str], fiscal_year: int, limit: int = 10) -> list[dict]:
    body = {"filters": _filters(recipient, fiscal_year), "fields": AWARD_FIELDS, "page": 1, "limit": limit,
            "sort": "Award Amount", "order": "desc"}
    resp = http.post(f"{API}/search/spending_by_award/", json=body, min_interval=0.3)
    save_raw(con, "usaspending", f"awards {recipient} FY{fiscal_year}", resp)
    return resp.get("results", [])


def load_company(con, company: dict, fiscal_year: int, max_pages: int = 1) -> dict:
    # contract_names overrides the aliases where subsidiaries file under names that don't carry the parent's
    recipient = [x.strip() for x in (company.get("contract_names") or "").split(";") if x.strip()] \
        or company.get("alias_list") or [company["search_name"]]
    total = 0.0
    n = 0
    for row in _category(con, "awarding_subagency", recipient, fiscal_year):
        amount = row.get("amount") or 0
        if amount <= 0:
            continue
        name = row.get("name") or "Unknown agency"
        parent = row.get("agency_abbreviation") or row.get("agency_name")
        aid = f"agency:{slug(name)}"
        upsert_entity(con, aid, "agency", name, parent=row.get("agency_name"), parent_abbreviation=parent,
                      code=row.get("code"))
        add_edge(con, aid, company["id"], "awarded_contract", source="usaspending", amount=amount, cycle=fiscal_year,
                 source_ref="https://www.usaspending.gov/search",
                 confidence=0.8, basis="obligations in fiscal year", fiscal_year=fiscal_year,
                 note=f"USAspending recipient search for {' / '.join(recipient)} (includes subsidiaries filed under that parent)")
        total += amount
        n += 1

    recipients = [{"name": r.get("name"), "uei": r.get("uei") or r.get("code"), "amount": r.get("amount")}
                  for r in _category(con, "recipient", recipient, fiscal_year, limit=25)]
    awards = [{"award_id": a.get("Award ID"), "recipient": a.get("Recipient Name"), "lifetime_value": a.get("Award Amount"),
               "agency": a.get("Awarding Sub Agency") or a.get("Awarding Agency"), "start": a.get("Start Date"),
               "end": a.get("End Date"), "description": (a.get("Description") or "")[:160],
               "url": f"https://www.usaspending.gov/award/{a.get('generated_internal_id')}"}
              for a in top_awards(con, recipient, fiscal_year)]
    row = con.execute("SELECT attrs FROM entities WHERE id = ?", [company["id"]]).fetchone()
    attrs = json.loads(row[0] or "{}") if row else {}
    attrs.setdefault("contracts", {})[str(fiscal_year)] = {
        "obligated": total, "matched_recipients": recipients, "top_awards": awards}
    con.execute("UPDATE entities SET attrs = ? WHERE id = ?", [json.dumps(attrs), company["id"]])
    return {"agencies": n, "dollars": round(total)}

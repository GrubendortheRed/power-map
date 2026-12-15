"""Federal contracts loader (USAspending API v2, https://api.usaspending.gov/).

Loads each seed company's largest contract awards (types A-D) in a federal
fiscal year, as agency -> company edges. No key needed.
"""
from __future__ import annotations

from .. import http
from ..db import add_edge, save_raw, slug, upsert_entity

URL = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
FIELDS = ["Award ID", "Recipient Name", "Award Amount", "Awarding Agency", "Awarding Sub Agency",
          "Start Date", "Description", "recipient_id", "generated_internal_id"]


def awards(con, recipient: str, fiscal_year: int, max_pages: int = 5):
    body = {
        "filters": {
            "award_type_codes": ["A", "B", "C", "D"],
            "recipient_search_text": [recipient],
            "time_period": [{"start_date": f"{fiscal_year - 1}-10-01", "end_date": f"{fiscal_year}-09-30"}],
        },
        "fields": FIELDS,
        "page": 1,
        "limit": 100,
        "sort": "Award Amount",
        "order": "desc",
    }
    for page in range(1, max_pages + 1):
        body["page"] = page
        resp = http.post(URL, json=body, min_interval=0.5)
        save_raw(con, "usaspending", f"{recipient} FY{fiscal_year} p{page}", resp)
        yield from resp.get("results", [])
        if not (resp.get("page_metadata") or {}).get("hasNext"):
            return


def load_company(con, company: dict, fiscal_year: int, max_pages: int = 5) -> dict:
    n, total = 0, 0.0
    for a in awards(con, company["search_name"], fiscal_year, max_pages):
        agency = a.get("Awarding Agency") or "Unknown agency"
        aid = f"agency:{slug(agency)}"
        upsert_entity(con, aid, "agency", agency)
        amount = a.get("Award Amount") or 0
        add_edge(con, aid, company["id"], "awarded_contract", source="usaspending",
                 source_ref=f"https://www.usaspending.gov/award/{a.get('generated_internal_id')}",
                 amount=amount, date=a.get("Start Date"), cycle=fiscal_year,
                 award_id=a.get("Award ID"), recipient_name=a.get("Recipient Name"),
                 sub_agency=a.get("Awarding Sub Agency"), description=(a.get("Description") or "")[:200],
                 confidence=0.9 if company["search_name"] in (a.get("Recipient Name") or "").upper() else 0.6)
        n += 1
        total += amount
    return {"awards": n, "dollars": total}

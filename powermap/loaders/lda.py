"""Lobbying loader (LDA.gov API, https://lda.gov/api/).

For each seed company, loads quarterly LD-2 filings where the company is the
client: the registrant (lobbying firm or in-house), reported income/expenses,
issue codes, bills described, agencies contacted, lobbyists (with covered
government positions = revolving door) and any disclosed foreign entities.

Anonymous access is limited to 15 requests/minute; set LDA_API_KEY for 120.
"""
from __future__ import annotations

import os

from .. import http
from ..db import add_edge, save_raw, slug, upsert_entity
from .seed import matches

BASE = "https://lda.gov/api/v1"


def _headers() -> dict:
    key = os.environ.get("LDA_API_KEY")
    return {"Authorization": f"Token {key}"} if key else {}


def _interval() -> float:
    return 0.6 if os.environ.get("LDA_API_KEY") else 4.1


def filings(con, client_name: str, year: int, max_pages: int = 20):
    url = f"{BASE}/filings/"
    params = {"client_name": client_name, "filing_year": year, "page_size": 25}
    for _ in range(max_pages):
        body = http.get(url, params=params, headers=_headers(), min_interval=_interval())
        save_raw(con, "lda", f"{url}?{params}", body)
        yield from body.get("results", [])
        url, params = body.get("next"), None
        if not url:
            return


def _amount(f: dict) -> float | None:
    # Outside firms report income from the client; in-house filers report expenses.
    for k in ("income", "expenses"):
        if f.get(k) not in (None, ""):
            return float(f[k])
    return None


def load_company(con, company: dict, year: int, max_pages: int = 20) -> dict:
    stats = {"filings": 0, "lobbyists": 0, "foreign": 0}
    seen = set()
    latest: dict[tuple, dict] = {}
    for alias in company.get("alias_list") or [company["search_name"]]:
        for f in filings(con, alias, year, max_pages):
            if not matches(company, (f.get("client") or {}).get("name")):
                continue  # API search is a substring match; keep only clients that are this company
            # An amendment replaces the original report for the same registrant, client and period.
            key = ((f.get("registrant") or {}).get("id"), (f.get("client") or {}).get("id"), f.get("filing_period"))
            if key not in latest or (f.get("dt_posted") or "") > (latest[key].get("dt_posted") or ""):
                latest[key] = f
    for f in latest.values():
        client = f.get("client") or {}
        reg = f.get("registrant") or {}
        reg_id = f"lda_registrant:{reg.get('id') or slug(reg.get('name', 'unknown'))}"
        upsert_entity(con, reg_id, "lobbying_firm", reg.get("name") or "Unknown registrant",
                      lda_id=reg.get("id"), address=", ".join(filter(None, [reg.get("address_1"), reg.get("city"), reg.get("state")])),
                      contact=reg.get("contact_name"))
        acts = f.get("lobbying_activities") or []
        issues = sorted({a.get("general_issue_code_display") or a.get("general_issue_code") for a in acts} - {None})
        agencies = sorted({g.get("name") for a in acts for g in (a.get("government_entities") or []) if g.get("name")})
        add_edge(con, company["id"], reg_id, "lobbies_through", source="lda",
                 source_ref=f.get("filing_document_url") or f.get("url") or f.get("filing_uuid"),
                 amount=_amount(f), date=(f.get("dt_posted") or "")[:10] or None, cycle=year,
                 period=f.get("filing_period_display") or f.get("filing_period"), issues=issues, agencies=agencies,
                 client_name=client.get("name"), filing_type=f.get("filing_type"),
                 bills=[a.get("description") for a in acts if a.get("description")][:20])
        stats["filings"] += 1
        if matches(company, reg.get("name")):
            upsert_entity(con, reg_id, "lobbying_firm", reg.get("name"), in_house=True)
        for a in acts:
            for lb in a.get("lobbyists") or []:
                person = lb.get("lobbyist") or {}
                full = " ".join(filter(None, [person.get("first_name"), person.get("last_name")])) or "Unknown"
                pid = f"lda_lobbyist:{person.get('id') or slug(full)}"
                if (pid, reg_id) in seen:
                    continue
                seen.add((pid, reg_id))
                upsert_entity(con, pid, "person", full.title(), lda_id=person.get("id"))
                add_edge(con, pid, reg_id, "lobbyist_for", source="lda", source_ref=f.get("filing_uuid"), cycle=year,
                         covered_position=lb.get("covered_position"))
                if lb.get("covered_position"):
                    add_edge(con, pid, f"revolving_door:{slug(lb['covered_position'])[:60]}", "formerly_held",
                             source="lda", source_ref=f.get("filing_uuid"), position=lb["covered_position"])
                    upsert_entity(con, f"revolving_door:{slug(lb['covered_position'])[:60]}", "government_position",
                                  lb["covered_position"][:120])
                stats["lobbyists"] += 1
        for fe in f.get("foreign_entities") or []:
            fid = f"foreign:{slug(fe.get('name', 'unknown'))}"
            upsert_entity(con, fid, "foreign_entity", fe.get("name") or "Unknown", country=fe.get("country_display") or fe.get("country"))
            add_edge(con, fid, company["id"], "foreign_interest", source="lda", source_ref=f.get("filing_uuid"),
                     amount=float(fe["contribution"]) if fe.get("contribution") not in (None, "") else None,
                     ownership_percentage=fe.get("ownership_percentage"))
            stats["foreign"] += 1
    return stats

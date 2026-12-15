"""Company profiles from SEC EDGAR (https://www.sec.gov/edgar/sec-api-documentation).

For each seed company with a US stock ticker: legal name, headquarters, state of
incorporation, industry code, exchange, former names, latest annual revenue
(from XBRL company facts) and a link to the latest 10-K. No key needed, but the
SEC asks every client to identify itself: set SEC_USER_AGENT to
"<name or project> <contact email>".
"""
from __future__ import annotations

import json
import os
from datetime import date

from .. import http
from ..db import save_raw

TICKERS = "https://www.sec.gov/files/company_tickers.json"
REVENUE_TAGS = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"]
_tickers: dict[str, dict] | None = None


def _headers() -> dict:
    return {"User-Agent": os.environ.get("SEC_USER_AGENT", "power-map research client (non-commercial) research@example.org")}


def _get(con, url: str):
    body = http.get(url, headers=_headers(), min_interval=0.15)  # SEC limit is 10 requests/second
    save_raw(con, "sec", url, {"keys": list(body)[:20]} if isinstance(body, dict) else None)
    return body


def cik_for(con, ticker: str) -> int | None:
    global _tickers
    if _tickers is None:
        _tickers = {v["ticker"]: v for v in _get(con, TICKERS).values()}
    row = _tickers.get((ticker or "").upper())
    return row["cik_str"] if row else None


def latest_revenue(facts: dict) -> dict | None:
    best = None
    gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    for tag in REVENUE_TAGS:
        for x in ((gaap.get(tag) or {}).get("units") or {}).get("USD", []):
            if x.get("form") != "10-K" or not x.get("start"):
                continue
            days = (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days
            if 350 <= days <= 380 and (best is None or x["end"] > best["end"]):
                best = {"end": x["end"], "value": x["val"], "tag": tag}
    return best


def load_company(con, company: dict) -> dict:
    cik = cik_for(con, company.get("ticker"))
    if not cik:
        return {"sec": "no ticker"}
    sub = _get(con, f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    biz = (sub.get("addresses") or {}).get("business") or {}
    recent = (sub.get("filings") or {}).get("recent") or {}
    tenk = None
    for form, acc, doc, filed in zip(recent.get("form", []), recent.get("accessionNumber", []),
                                     recent.get("primaryDocument", []), recent.get("filingDate", [])):
        if form == "10-K":
            tenk = {"filed": filed, "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"}
            break
    try:
        revenue = latest_revenue(_get(con, f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"))
    except Exception:  # some filers have no XBRL facts
        revenue = None
    profile = {
        "legal_name": sub.get("name"),
        "cik": cik,
        "edgar": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}",
        "industry_code": sub.get("sicDescription"),
        "headquarters": ", ".join(filter(None, [biz.get("city", "").title(), biz.get("stateOrCountry")])),
        "incorporated_in": sub.get("stateOfIncorporation"),
        "exchange": ", ".join(filter(None, sub.get("exchanges") or [])),
        "former_names": [f["name"] for f in sub.get("formerNames") or []],
        "latest_10k": tenk,
        "annual_revenue": revenue,
    }
    row = con.execute("SELECT attrs FROM entities WHERE id = ?", [company["id"]]).fetchone()
    attrs = json.loads(row[0] or "{}") if row else {}
    attrs["sec"] = profile
    con.execute("UPDATE entities SET attrs = ? WHERE id = ?", [json.dumps(attrs), company["id"]])
    return {"sec": profile["legal_name"], "revenue": (revenue or {}).get("value")}

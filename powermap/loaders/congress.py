"""Members of Congress and their committee seats (github.com/unitedstates/congress-legislators, public domain).

Matches FEC candidate ids to sitting members and adds to each candidate entity:
official name, bioguide id, chamber, committee and subcommittee seats (with
Chair / Ranking Member titles) and whether they sit on a defense committee.
"""
from __future__ import annotations

import json

import requests
import yaml

BASE = "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/"
# Armed Services in both chambers, and the defense subcommittees of Appropriations.
DEFENSE_COMMITTEES = {"HSAS", "SSAS", "HSAP02", "SSAP02"}


def _yaml(name: str):
    r = requests.get(BASE + name, timeout=120)
    r.raise_for_status()
    return yaml.safe_load(r.text)


def load(con) -> dict:
    legislators = _yaml("legislators-current.yaml")
    committees = _yaml("committees-current.yaml")
    membership = _yaml("committee-membership-current.yaml")

    names = {}
    for c in committees:
        names[c["thomas_id"]] = c["name"]
        for s in c.get("subcommittees") or []:
            names[c["thomas_id"] + s["thomas_id"]] = f"{c['name']}: {s['name']}"
    seats: dict[str, list[dict]] = {}
    for code, members in membership.items():
        for m in members:
            seats.setdefault(m["bioguide"], []).append({"code": code, "name": names.get(code, code), "title": m.get("title")})

    by_fec = {}
    for leg in legislators:
        for fid in leg["id"].get("fec") or []:
            by_fec[fid] = leg

    stats = {"matched": 0, "defense_committee": 0}
    for cid, attrs in con.execute("SELECT id, attrs FROM entities WHERE kind = 'candidate'").fetchall():
        a = json.loads(attrs or "{}")
        leg = by_fec.get(a.get("fec_id"))
        if not leg:
            continue
        term = leg["terms"][-1]
        mine = seats.get(leg["id"]["bioguide"], [])
        a["member"] = {
            "name": leg["name"].get("official_full") or f"{leg['name']['first']} {leg['name']['last']}",
            "bioguide": leg["id"]["bioguide"],
            "chamber": "Senate" if term["type"] == "sen" else "House",
            "state": term.get("state"), "district": term.get("district"), "party": term.get("party"),
            "committees": mine,
            "defense_committees": sorted({s["code"] for s in mine} & DEFENSE_COMMITTEES),
            "congress_url": f"https://bioguide.congress.gov/search/bio/{leg['id']['bioguide']}",
        }
        con.execute("UPDATE entities SET attrs = ? WHERE id = ?", [json.dumps(a), cid])
        stats["matched"] += 1
        stats["defense_committee"] += bool(a["member"]["defense_committees"])
    stats["members_on_defense_committees"] = len({m["bioguide"] for code in DEFENSE_COMMITTEES for m in membership.get(code, [])})
    stats["members_total"] = len(legislators)
    return stats

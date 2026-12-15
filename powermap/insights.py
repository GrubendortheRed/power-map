"""Findings: patterns computed from the database, each pointing at the nodes that show it.

Every finding is arithmetic on filed records. They describe who pays whom and
who used to work where; none of them shows that money changed a decision.
"""
from __future__ import annotations

import collections
import json
import re
import statistics

DEFENSE_CODES = {"HSAS": "House Armed Services", "SSAS": "Senate Armed Services",
                 "HSAP02": "House defense appropriations", "SSAP02": "Senate defense appropriations"}
PARTY_COMMITTEES = {"NRCC", "DCCC", "NRSC", "DSCC"}


def _m(x: float) -> str:
    if abs(x) >= 1e9:
        return f"${x / 1e9:.1f}B"
    if abs(x) >= 1e6:
        return f"${x / 1e6:.1f}M"
    return f"${x / 1e3:,.0f}K" if abs(x) >= 1e3 else f"${x:,.0f}"


def _pct(a: float, b: float) -> str:
    return f"{100 * a / b:.0f}%" if b else "n/a"


def compute(con) -> list[dict]:
    E = {i: {"kind": k, "name": n, "attrs": json.loads(a or "{}")}
         for i, k, n, a in con.execute("SELECT id, kind, name, attrs FROM entities").fetchall()}
    edges = [{"src": s, "dst": d, "kind": k, "amount": a or 0.0}
             for s, d, k, a in con.execute("SELECT src, dst, kind, amount FROM edges").fetchall()]
    by_kind = collections.defaultdict(list)
    for e in edges:
        by_kind[e["kind"]].append(e)
    pac_co = {e["dst"]: e["src"] for e in by_kind["sponsors_pac"]}
    gifts = [e for e in by_kind["contributes"] if e["src"] in pac_co]
    cand = [e for e in gifts if E.get(e["dst"], {}).get("kind") == "candidate"]
    member = lambda i: E[i]["attrs"].get("member")  # noqa: E731
    name = lambda i: E[i]["name"]  # noqa: E731
    out: list[dict] = []
    if not cand:
        return out

    # 1. Money follows the committees that write the defense budget.
    per, npacs = collections.defaultdict(float), collections.defaultdict(set)
    for e in cand:
        per[e["dst"]] += e["amount"]
        npacs[e["dst"]].add(e["src"])
    sitting = [i for i in per if member(i)]
    dc = [i for i in sitting if member(i)["defense_committees"]]
    other = [i for i in sitting if not member(i)["defense_committees"]]
    to_sitting = sum(per[i] for i in sitting)
    to_dc = sum(per[i] for i in dc)
    seats = con.execute("SELECT count(*) FROM entities WHERE kind = 'candidate'").fetchone()[0]
    if dc and other:
        leaders = []
        for i in sorted(dc, key=per.get, reverse=True):
            titles = [c for c in member(i)["committees"] if c["code"] in DEFENSE_CODES and c.get("title")]
            if titles:
                leaders.append(f"{member(i)['name']} ({titles[0]['title']}, {DEFENSE_CODES[titles[0]['code']]}): "
                               f"{_m(per[i])} from {len(npacs[i])} PACs")
        out.append({
            "id": "committees",
            "title": "PAC money concentrates on the members who write the defense budget",
            "text": (f"Members on Armed Services or the defense appropriations subcommittees received {_m(to_dc)}, "
                     f"{_pct(to_dc, to_sitting)} of what the {len(pac_co)} company PACs gave to sitting members. "
                     f"The typical (median) member on those committees got {_m(statistics.median(per[i] for i in dc))}; "
                     f"the typical member elsewhere got {_m(statistics.median(per[i] for i in other))}. "
                     "Both parties' committee leaders are near the top: " + "; ".join(leaders[:6]) + ". "
                     "Senators not up for election in 2026 receive less this cycle, so Senate figures understate them."),
            "nodes": sorted(dc, key=per.get, reverse=True)[:15] + sorted({e["src"] for e in cand}),
        })

    # 2. Both parties.
    party = collections.defaultdict(float)
    for e in cand:
        party[E[e["dst"]]["attrs"].get("party", "?")] += e["amount"]
    pc = [i for i, x in E.items() if x["kind"] == "committee" and x["name"] in PARTY_COMMITTEES]
    pc_amt = {i: sum(e["amount"] for e in gifts if e["dst"] == i) for i in pc}
    pc_n = {i: len({e["src"] for e in gifts if e["dst"] == i}) for i in pc}
    lean = []
    for p in pac_co:
        r = sum(e["amount"] for e in cand if e["src"] == p and E[e["dst"]]["attrs"].get("party") == "REP")
        d = sum(e["amount"] for e in cand if e["src"] == p and E[e["dst"]]["attrs"].get("party") in ("DEM", "DFL"))
        if r + d >= 200_000:
            lean.append((r / (r + d), p))
    lean.sort()
    total = sum(party.values())
    out.append({
        "id": "both-parties",
        "title": "The industry funds both parties, tilted toward the majority",
        "text": (f"Of {_m(total)} to candidates, {_pct(party.get('REP', 0), total)} went to Republicans and "
                 f"{_pct(party.get('DEM', 0) + party.get('DFL', 0), total)} to Democrats; Republicans hold both chambers and every committee chair. "
                 "The four congressional campaign committees got almost the same amounts: "
                 + ", ".join(f"{name(i)} {_m(pc_amt[i])} from {pc_n[i]} PACs" for i in sorted(pc, key=lambda i: name(i)))
                 + "."
                 + (f" Among PACs giving at least $200K to candidates, {name(pac_co[lean[0][1]])}'s PAC was the least Republican-leaning "
                    f"({lean[0][0]:.0%} Republican) and {name(pac_co[lean[-1][1]])}'s the most ({lean[-1][0]:.0%})." if lean else "")),
        "nodes": pc + [p for _, p in lean],
    })

    # 3. Same lobbyists, competing companies.
    firm_clients = collections.defaultdict(set)
    firm_amt = collections.defaultdict(float)
    for e in by_kind["lobbies_through"]:
        if not E[e["dst"]]["attrs"].get("in_house"):
            firm_clients[e["dst"]].add(e["src"])
            firm_amt[e["dst"]] += e["amount"]
    shared = sorted((f for f in firm_clients if len(firm_clients[f]) >= 4),
                    key=lambda f: (-len(firm_clients[f]), -firm_amt[f]))
    if shared:
        out.append({
            "id": "shared-firms",
            "title": "Competing contractors hire the same outside lobbying firms",
            "text": (f"{len(shared)} outside firms each lobby for four or more of the {sum(1 for x in E.values() if x['kind'] == 'company')} companies. "
                     + "; ".join(f"{name(f)}: {len(firm_clients[f])} clients, {_m(firm_amt[f])} "
                                 f"({', '.join(sorted(name(c) for c in firm_clients[f])[:7])})" for f in shared[:5])
                     + ". The same firm can carry several rivals' requests to the same committees."),
            "nodes": shared[:8] + sorted({c for f in shared[:8] for c in firm_clients[f]}),
        })

    # 4. Revolving door into the defense committees.
    lob_for = collections.defaultdict(set)
    for e in by_kind["lobbyist_for"]:
        lob_for[e["src"]].add(e["dst"])
    pos = collections.defaultdict(list)
    for e in by_kind["formerly_held"]:
        pos[e["src"]].append(E[e["dst"]]["name"])
    committee_re = re.compile(r"armed serv|\bSASC\b|\bHASC\b|approp", re.I)
    hill = [p for p in pos if any(committee_re.search(x) for x in pos[p])]
    by_client = collections.Counter(c for p in hill for f in lob_for[p] for c in firm_clients.get(f, set()) | (
        {e["src"] for e in by_kind["lobbies_through"] if e["dst"] == f}))
    if pos:
        out.append({
            "id": "revolving-door",
            "title": "Many of the lobbyists used to work in government, some on the defense committees",
            "text": (f"{len(pos)} of the {len(lob_for)} lobbyists on these companies' reports disclose past government jobs "
                     f"({_pct(len(pos), len(lob_for))}). {len(hill)} list Armed Services or Appropriations staff jobs. "
                     "Companies whose lobbying teams include the most of them: "
                     + ", ".join(f"{name(c)} ({n})" for c, n in by_client.most_common(6))
                     + ". Turn on 'Revolving door' to see the jobs as filed."),
            "nodes": hill + [c for c, _ in by_client.most_common(6)],
        })

    # 5. A lobbyist's former boss gets money from the lobbyist's client.
    names = {}
    for i in sitting:
        m = member(i)
        parts = m["name"].replace(",", "").split()
        if len(parts) >= 2:
            names[i] = (parts[0], parts[-1], m["chamber"])
    co_cand = collections.defaultdict(float)
    for e in cand:
        co_cand[(pac_co[e["src"]], e["dst"])] += e["amount"]
    clients_of = collections.defaultdict(set)
    for e in by_kind["lobbies_through"]:
        clients_of[e["dst"]].add(e["src"])
    pairs = {}
    for p, jobs in pos.items():
        text = " ".join(jobs)
        for i, (first, last, chamber) in names.items():
            title = r"(?:Sen\.?|Senator)" if chamber == "Senate" else r"(?:Rep\.?|Congressman|Congresswoman|Representative)"
            if not re.search(rf"{title}\s+{re.escape(first)}\s+(?:\w\.?\s+)?{re.escape(last)}\b", text):
                continue
            for f in lob_for[p]:
                for c in clients_of[f]:
                    if co_cand.get((c, i)):
                        pairs.setdefault((p, i, c), (f, co_cand[(c, i)]))
    if pairs:
        top = sorted(pairs.items(), key=lambda kv: -kv[1][1])
        out.append({
            "id": "former-bosses",
            "title": "Lobbyists' former bosses receive money from the lobbyists' clients",
            "text": (f"{len({k[0] for k in pairs})} lobbyists list a job with a sitting member, and the company they lobby for "
                     f"also gave that member PAC money ({len(pairs)} lobbyist–member–company links). Examples: "
                     + "; ".join(f"{name(p)} ({name(f)}) once worked for {member(i)['name']}; {name(c)}'s PAC gave {_m(a)}"
                                 for (p, i, c), (f, a) in top[:6])
                     + ". Matched by the member's full name in the lobbyist's filed job history. Check the filing before relying on one."),
            "nodes": sorted({x for (p, i, c) in pairs for x in (p, i, c)} | {f for f, _ in pairs.values()}
                            | {pac for pac, co in pac_co.items() if co in {c for (_, _, c) in pairs}}),
            # Not a filed relationship: the job history text names the member. Drawn dashed.
            "links": sorted({(p, i, "worked for (per job history)") for (p, i, _) in pairs}),
        })

    # 6. Who spends most on lobbying for each contract dollar.
    k = collections.defaultdict(float)
    for e in by_kind["awarded_contract"]:
        k[e["dst"]] += e["amount"]
    lob = collections.defaultdict(float)
    for e in by_kind["lobbies_through"]:
        lob[e["src"]] += e["amount"]
    ratio = sorted((c for c in k if k[c] > 5e8), key=lambda c: -lob[c] / k[c])
    if ratio:
        out.append({
            "id": "intensity",
            "title": f"{name(ratio[0])} and {name(ratio[1])} lobby the most per contract dollar",
            "text": ("Lobbying spent for every $1,000 of contract obligations (FY2025–26): "
                     + ", ".join(f"{name(c)} ${1000 * lob[c] / k[c]:.2f}" for c in ratio[:5])
                     + "; compared with " + ", ".join(f"{name(c)} ${1000 * lob[c] / k[c]:.2f}" for c in ratio[-4:])
                     + ". Lockheed still spends the most in total. A high ratio often means a company is pushing to grow its share, "
                     "not that it has more influence."),
            "nodes": ratio[:5] + ratio[-4:],
        })

    # 7. Foreign-owned contractors.
    fo = [e for e in by_kind["foreign_owner"]]
    if fo:
        subs = [e["dst"] for e in fo]
        g = sum(e["amount"] for e in gifts if pac_co[e["src"]] in subs)
        out.append({
            "id": "foreign-owned",
            "title": "Foreign-owned contractors take part in US politics through their US arms",
            "text": (f"The US subsidiaries of {', '.join(sorted(name(e['src']) for e in fo))} received {_m(sum(k[s] for s in subs))} "
                     f"in contract obligations, spent {_m(sum(lob[s] for s in subs))} on lobbying, and their US employee PACs gave {_m(g)}. "
                     "Federal law bars foreign nationals from political giving; these PACs must be run and funded by US citizens or residents."),
            "nodes": [e["src"] for e in fo] + subs + [p for p, c in pac_co.items() if c in subs],
        })

    # 8. Where the contract money comes from.
    agency = collections.defaultdict(float)
    for e in by_kind["awarded_contract"]:
        agency[e["src"]] += e["amount"]
    total_k = sum(agency.values())
    if total_k:
        top_co = sorted(k, key=k.get, reverse=True)
        out.append({
            "id": "contracts",
            "title": "Five companies hold most of the contract money",
            "text": (f"The companies here were obligated {_m(total_k)} in FY2025–26. "
                     f"The top five ({', '.join(name(c) for c in top_co[:5])}) got {_pct(sum(k[c] for c in top_co[:5]), total_k)}; "
                     f"Lockheed alone {_pct(k[top_co[0]], total_k)}. The biggest buyers: "
                     + ", ".join(f"{name(a)} {_m(v)}" for a, v in sorted(agency.items(), key=lambda kv: -kv[1])[:4]) + "."),
            "nodes": top_co[:5] + [a for a, _ in sorted(agency.items(), key=lambda kv: -kv[1])[:4]],
        })
    return out

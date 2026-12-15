"""FEC loader from the bulk data files (https://www.fec.gov/data/browse-data/?tab=bulk-data).

No API key needed. For a two-year cycle it downloads (and caches under
data/fec_bulk/<cycle>/):

  cm   committee master        -> which PACs a seed company sponsors (Form 1 "connected organization")
  cn   candidate master        -> candidate name, party, office, state
  ccl  candidate-committee map -> which candidate a campaign committee belongs to
  oth  committee-to-committee  -> each company PAC's contributions to campaigns,
                                  leadership PACs, party committees and other PACs
  pas2 committee-to-candidate  -> independent expenditures for/against candidates (24E/24A)

Edges:
  company  -sponsors_pac->  PAC                  (confidence 1.0 when the PAC names the company as
                                                  its connected organization, 0.8 if only its name matches)
  PAC      -contributes->   candidate            (gifts to a candidate's own committee, summed per row)
  PAC      -contributes->   committee            (leadership PACs, parties, other PACs)
  PAC      -independent_expenditure-> candidate  (attrs.support_oppose = support | oppose)
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import requests

from ..db import add_edge, upsert_entity
from . import seed

BULK = "https://www.fec.gov/files/bulk-downloads/{year}/{name}{yy}.zip"
CACHE = Path("data/fec_bulk")

CM_COLS = ["CMTE_ID", "CMTE_NM", "TRES_NM", "CMTE_ST1", "CMTE_ST2", "CMTE_CITY", "CMTE_ST", "CMTE_ZIP",
           "CMTE_DSGN", "CMTE_TP", "CMTE_PTY_AFFILIATION", "CMTE_FILING_FREQ", "ORG_TP", "CONNECTED_ORG_NM", "CAND_ID"]
CN_COLS = ["CAND_ID", "CAND_NAME", "CAND_PTY_AFFILIATION", "CAND_ELECTION_YR", "CAND_OFFICE_ST", "CAND_OFFICE",
           "CAND_OFFICE_DISTRICT", "CAND_ICI", "CAND_STATUS", "CAND_PCC", "CAND_ST1", "CAND_ST2", "CAND_CITY",
           "CAND_ST", "CAND_ZIP"]
CCL_COLS = ["CAND_ID", "CAND_ELECTION_YR", "FEC_ELECTION_YR", "CMTE_ID", "CMTE_TP", "CMTE_DSGN", "LINKAGE_ID"]
TX_COLS = ["CMTE_ID", "AMNDT_IND", "RPT_TP", "TRANSACTION_PGI", "IMAGE_NUM", "TRANSACTION_TP", "ENTITY_TP", "NAME",
           "CITY", "STATE", "ZIP_CODE", "EMPLOYER", "OCCUPATION", "TRANSACTION_DT", "TRANSACTION_AMT", "OTHER_ID",
           "CAND_ID", "TRAN_ID", "FILE_NUM", "MEMO_CD", "MEMO_TEXT", "SUB_ID"]  # pas2
OTH_COLS = [c for c in TX_COLS if c != "CAND_ID"]  # the committee-to-committee file has no candidate column

PAC_TYPES = {"N", "Q"}                     # non-qualified and qualified PACs (corporate SSFs file as these)
CANDIDATE_CMTE_TYPES = {"H", "S", "P"}
GIFT_TYPES = {"24K", "24Z"}                # contribution / in-kind contribution made to a committee
IE_TYPES = {"24E": "support", "24A": "oppose"}
CMTE_TYPE_NAMES = {"H": "House campaign", "S": "Senate campaign", "P": "Presidential campaign",
                   "X": "Party (non-qualified)", "Y": "Party", "Z": "National party nonfederal",
                   "N": "PAC", "Q": "PAC", "O": "Super PAC", "U": "Single-candidate IE committee",
                   "V": "Hybrid PAC", "W": "Hybrid PAC", "I": "IE filer", "C": "Communication cost filer",
                   "D": "Delegate committee", "E": "Electioneering filer"}
DESIGNATION_NAMES = {"A": "authorized by a candidate", "B": "lobbyist/registrant PAC", "D": "leadership PAC",
                     "J": "joint fundraiser", "P": "principal campaign committee", "U": "unauthorized"}


def _path(cycle: int, name: str) -> Path:
    yy = str(cycle)[-2:]
    p = CACHE / str(cycle) / f"{name}{yy}.zip"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        url = BULK.format(year=cycle, name=name, yy=yy)
        with requests.get(url, stream=True, timeout=600) as r:
            r.raise_for_status()
            tmp = p.with_suffix(".part")
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(1 << 20):
                    fh.write(chunk)
            tmp.rename(p)
    return p


def _rows(cycle: int, name: str, cols: list[str], prefix_filter: set[str] | None = None):
    """Yield dict rows. prefix_filter: only rows whose first field (filer committee id) is in the set."""
    with zipfile.ZipFile(_path(cycle, name)) as z:
        with z.open(z.namelist()[0]) as fh:
            for line in io.TextIOWrapper(fh, encoding="latin-1"):
                if prefix_filter is not None and line[:9] not in prefix_filter:
                    continue
                parts = line.rstrip("\n").split("|")
                yield dict(zip(cols, parts))


def _date(mmddyyyy: str) -> str | None:
    s = (mmddyyyy or "").strip()
    return f"{s[4:8]}-{s[0:2]}-{s[2:4]}" if len(s) == 8 else None


def _amount(s: str) -> float:
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


class Lookups:
    def __init__(self, cycle: int):
        self.cycle = cycle
        self.cm = {r["CMTE_ID"]: r for r in _rows(cycle, "cm", CM_COLS)}
        self.cn = {r["CAND_ID"]: r for r in _rows(cycle, "cn", CN_COLS)}
        self.ccl: dict[str, str] = {}
        for r in _rows(cycle, "ccl", CCL_COLS):
            self.ccl.setdefault(r["CMTE_ID"], r["CAND_ID"])

    def candidate_of(self, cmte_id: str) -> str | None:
        c = self.cm.get(cmte_id) or {}
        if c.get("CMTE_TP") not in CANDIDATE_CMTE_TYPES:
            return None
        return c.get("CAND_ID") or self.ccl.get(cmte_id)


def committee_entity(con, lk: Lookups, cmte_id: str, fallback_name: str = "") -> str:
    c = lk.cm.get(cmte_id) or {}
    eid = f"fec_committee:{cmte_id}"
    upsert_entity(con, eid, "committee", c.get("CMTE_NM") or fallback_name or cmte_id,
                  fec_id=cmte_id, committee_type=c.get("CMTE_TP"),
                  committee_type_name=CMTE_TYPE_NAMES.get(c.get("CMTE_TP", "")),
                  designation=c.get("CMTE_DSGN"), designation_name=DESIGNATION_NAMES.get(c.get("CMTE_DSGN", "")),
                  party=c.get("CMTE_PTY_AFFILIATION"), state=c.get("CMTE_ST"), treasurer=c.get("TRES_NM"),
                  connected_org=c.get("CONNECTED_ORG_NM"),
                  address=", ".join(filter(None, [c.get("CMTE_ST1"), c.get("CMTE_CITY"), c.get("CMTE_ST")])))
    return eid


def candidate_entity(con, lk: Lookups, cand_id: str) -> str:
    c = lk.cn.get(cand_id) or {}
    eid = f"fec_candidate:{cand_id}"
    name = c.get("CAND_NAME") or cand_id
    upsert_entity(con, eid, "candidate", name, fec_id=cand_id, party=c.get("CAND_PTY_AFFILIATION"),
                  office=c.get("CAND_OFFICE") or cand_id[0], state=c.get("CAND_OFFICE_ST"),
                  district=c.get("CAND_OFFICE_DISTRICT"), incumbent=c.get("CAND_ICI"))
    return eid


def find_pacs(lk: Lookups, company: dict) -> list[tuple[dict, float]]:
    out = []
    for c in lk.cm.values():
        if c.get("CMTE_TP") not in PAC_TYPES or c.get("CMTE_DSGN") == "D":
            continue
        if seed.matches(company, c.get("CONNECTED_ORG_NM")):
            out.append((c, 1.0))
        elif c.get("ORG_TP") == "C" and seed.matches(company, c.get("CMTE_NM")):
            out.append((c, 0.8))
    return out


def load(con, companies: list[dict], cycle: int) -> dict:
    lk = Lookups(cycle)
    pac_owner: dict[str, dict] = {}
    stats = {"pacs": 0, "gifts": 0, "gift_dollars": 0.0, "ies": 0}
    for company in companies:
        for c, conf in find_pacs(lk, company):
            pid = committee_entity(con, lk, c["CMTE_ID"])
            add_edge(con, company["id"], pid, "sponsors_pac", source="fec", confidence=conf,
                     source_ref=f"https://www.fec.gov/data/committee/{c['CMTE_ID']}/",
                     note="Form 1 connected organization" if conf == 1.0 else "matched by committee name only")
            pac_owner[c["CMTE_ID"]] = company
            stats["pacs"] += 1
    if not pac_owner:
        return stats
    ids = set(pac_owner)

    for r in _rows(cycle, "oth", OTH_COLS, ids):
        if r["TRANSACTION_TP"] not in GIFT_TYPES or r.get("MEMO_CD") == "X" or not r.get("OTHER_ID"):
            continue
        amt = _amount(r["TRANSACTION_AMT"])
        src = f"fec_committee:{r['CMTE_ID']}"
        cand = lk.candidate_of(r["OTHER_ID"])
        if cand:
            dst = candidate_entity(con, lk, cand)
            via = r["OTHER_ID"]
        else:
            dst = committee_entity(con, lk, r["OTHER_ID"], r.get("NAME", ""))
            via = None
        add_edge(con, src, dst, "contributes", source="fec", amount=amt, date=_date(r["TRANSACTION_DT"]), cycle=cycle,
                 source_ref=f"https://docquery.fec.gov/cgi-bin/fecimg/?{r['IMAGE_NUM']}", sub_id=r["SUB_ID"],
                 via_committee=via, recipient_name=r.get("NAME"))
        stats["gifts"] += 1
        stats["gift_dollars"] += amt

    for r in _rows(cycle, "pas2", TX_COLS, ids):
        so = IE_TYPES.get(r["TRANSACTION_TP"])
        if not so or not r.get("CAND_ID") or r.get("MEMO_CD") == "X":
            continue
        add_edge(con, f"fec_committee:{r['CMTE_ID']}", candidate_entity(con, lk, r["CAND_ID"]), "independent_expenditure",
                 source="fec", amount=_amount(r["TRANSACTION_AMT"]), date=_date(r["TRANSACTION_DT"]), cycle=cycle,
                 source_ref=f"https://docquery.fec.gov/cgi-bin/fecimg/?{r['IMAGE_NUM']}", sub_id=r["SUB_ID"],
                 support_oppose=so)
        stats["ies"] += 1
    return stats

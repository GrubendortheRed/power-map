"""Offline tests: storage, de-duplication, loader parsing with stubbed HTTP, export."""
from pathlib import Path

from powermap import db, export, http
from powermap.loaders import seed, usaspending


def test_seed_and_dedupe(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    rows = seed.load(con, Path("seeds/defense_companies.csv"), "defense")
    assert any(r["name"] == "Lockheed Martin" for r in rows)
    seed.load(con, Path("seeds/defense_companies.csv"), "defense")  # re-run must not duplicate
    n = con.execute("SELECT count(*) FROM edges WHERE kind = 'foreign_owner'").fetchone()[0]
    assert n == 4


def test_usaspending_parse_and_export(tmp_path, monkeypatch):
    con = db.connect(tmp_path / "t.duckdb")
    company = seed.load(con, Path("seeds/defense_companies.csv"), "defense")[0]

    def fake_post(url, **kw):
        if "awarding_subagency" in url:
            return {"results": [{"name": "Department of the Navy", "agency_name": "Department of Defense",
                                 "agency_abbreviation": "DOD", "code": "USN", "amount": 1e9}]}
        if "category/recipient" in url:
            return {"results": [{"name": "LOCKHEED MARTIN CORP", "uei": "X", "amount": 1e9}]}
        return {"results": [{"Award ID": "X1", "Recipient Name": "LOCKHEED MARTIN CORP", "Award Amount": 5e9,
                             "Awarding Sub Agency": "Department of the Navy", "generated_internal_id": "CONT_AWD_X1"}]}

    monkeypatch.setattr(http, "post", fake_post)
    assert usaspending.load_company(con, company, 2025) == {"agencies": 1, "dollars": 1e9}
    usaspending.load_company(con, company, 2026)
    g = export.build(con)
    e = [x for x in g["edges"] if x["kind"] == "awarded_contract"][0]
    assert e["src"] == "agency:department-of-the-navy" and e["amount"] == 2e9  # two fiscal years add up
    lm = [n for n in g["nodes"] if n["id"] == company["id"]][0]
    assert lm["attrs"]["contracts"]["2025"]["top_awards"][0]["lifetime_value"] == 5e9


def test_name_matching(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    cs = {c["name"]: c for c in seed.load(con, Path("seeds/defense_companies.csv"), "defense")}
    assert seed.matches(cs["RTX (Raytheon)"], "RTX CORPORATION AND AFFILIATES (FKA RAYTHEON TECHNOLOGIES)")
    assert not seed.matches(cs["Parsons"], "WSP USA (FKA PARSONS BRINCKERHOFF, INC.)")
    assert not seed.matches(cs["GE Aerospace"], "PORTLAND GENERAL ELECTRIC")
    assert not seed.matches(cs["Space Exploration Technologies (SpaceX)"], "COALITION FOR DEEP SPACE EXPLORATION")
    assert seed.matches(cs["KBR"], "KBR, INC.") and not seed.matches(cs["KBR"], "KBRW LLC")


def test_fec_bulk(tmp_path, monkeypatch):
    import io, zipfile
    from powermap.loaders import fec_bulk
    cache = tmp_path / "bulk"
    monkeypatch.setattr(fec_bulk, "CACHE", cache)
    (cache / "2026").mkdir(parents=True)

    def put(name, lines):
        with zipfile.ZipFile(cache / "2026" / f"{name}26.zip", "w") as z:
            z.writestr(f"{name}.txt", "\n".join(lines) + "\n")

    put("cm", ["C00303024|LOCKHEED MARTIN CORPORATION EMPLOYEES PAC|T|A||ARLINGTON|VA|22202|B|Q||M|C|LOCKHEED MARTIN CORPORATION|",
               "C00000001|SMITH FOR CONGRESS|T|A||X|TX|1|P|H|REP|Q|||H0TX01000",
               "C00000002|SOME LEADERSHIP PAC|T|A||X|TX|1|D|Q||Q|||"])
    put("cn", ["H0TX01000|SMITH, JANE|REP|2026|TX|H|01|I|C|C00000001|||||"])
    put("ccl", ["H0TX01000|2026|2026|C00000001|H|P|1"])
    put("oth", ["C00303024|N|Q1|P2026|111|24K|CCM|SMITH FOR CONGRESS|X|TX|1|||01152025|2500|C00000001|SB1|1|||900",
                "C00303024|N|Q1|P2026|111|24K|PAC|SOME LEADERSHIP PAC|X|TX|1|||01152025|5000|C00000002|SB2|1|||901",
                "C00303024|N|Q1|P2026|111|24K|CCM|SMITH FOR CONGRESS|X|TX|1|||01152025|2500|C00000001|SB3|1|X||902",
                "C09999999|N|Q1|P2026|111|24K|CCM|SMITH FOR CONGRESS|X|TX|1|||01152025|999|C00000001|SB4|1|||903"])
    put("pas2", [])
    con = db.connect(tmp_path / "t.duckdb")
    companies = [c for c in seed.load(con, Path("seeds/defense_companies.csv"), "defense") if c["name"] == "Lockheed Martin"]
    stats = fec_bulk.load(con, companies, 2026)
    assert stats["pacs"] == 1 and stats["gifts"] == 2 and stats["gift_dollars"] == 7500  # memo row and other PAC skipped
    g = export.build(con)
    by = {(e["src"], e["dst"]): e for e in g["edges"]}
    assert by[("fec_committee:C00303024", "fec_candidate:H0TX01000")]["amount"] == 2500
    assert by[("fec_committee:C00303024", "fec_committee:C00000002")]["amount"] == 5000
    assert by[("company:lockheed-martin", "fec_committee:C00303024")]["confidence"] == 1.0
    from powermap import insights
    found = {f["id"]: f for f in insights.compute(con)}
    assert found["both-parties"]["text"].startswith("Of $2K to candidates, 100% went to Republicans")

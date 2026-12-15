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
    page = {"results": [{"Award ID": "X1", "Recipient Name": "LOCKHEED MARTIN CORP", "Award Amount": 1e9,
                         "Awarding Agency": "Department of Defense", "Start Date": "2024-01-02",
                         "generated_internal_id": "CONT_AWD_X1"}],
            "page_metadata": {"hasNext": False}}
    monkeypatch.setattr(http, "post", lambda *a, **k: page)
    stats = usaspending.load_company(con, company, 2024)
    assert stats == {"awards": 1, "dollars": 1e9}
    g = export.build(con)
    e = [x for x in g["edges"] if x["kind"] == "awarded_contract"][0]
    assert e["src"] == "agency:department-of-defense" and e["amount"] == 1e9
    assert e["refs"][0].endswith("CONT_AWD_X1")

"""DuckDB storage: one table of entities, one of edges, one of raw API responses.

Every edge carries the filing it came from (source + source_ref) so any line on
the map can be traced back to a public record.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import duckdb

DEFAULT_DB = Path(os.environ.get("POWERMAP_DB", "data/powermap.duckdb"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    id          VARCHAR PRIMARY KEY,   -- e.g. 'company:lockheed-martin', 'fec_committee:C00303024'
    kind        VARCHAR NOT NULL,      -- company | person | committee | candidate | lobbying_firm | agency | foreign_entity | nonprofit
    name        VARCHAR NOT NULL,
    industry    VARCHAR,               -- e.g. 'defense'
    attrs       JSON                   -- identifiers and extra fields (party, state, ticker, country...)
);

CREATE TABLE IF NOT EXISTS edges (
    src         VARCHAR NOT NULL,
    dst         VARCHAR NOT NULL,
    kind        VARCHAR NOT NULL,      -- sponsors_pac | contributes | lobbies_for | hires_lobbyist | awarded_contract | foreign_owner ...
    amount      DOUBLE,
    date        DATE,
    cycle       INTEGER,
    source      VARCHAR NOT NULL,      -- fec | lda | usaspending | seed
    source_ref  VARCHAR,               -- filing id / award id / url
    confidence  DOUBLE DEFAULT 1.0,    -- 1.0 = filed relationship; lower = inferred or name-matched
    attrs       JSON,
    edge_id     VARCHAR PRIMARY KEY    -- hash of the identifying fields, so re-runs don't duplicate
);

CREATE TABLE IF NOT EXISTS raw (
    source      VARCHAR,
    request     VARCHAR,
    fetched_at  TIMESTAMP DEFAULT current_timestamp,
    body        JSON
);
"""


def connect(path: Path | str = DEFAULT_DB) -> duckdb.DuckDBPyConnection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(SCHEMA)
    return con


def slug(text: str) -> str:
    out = "".join(c.lower() if c.isalnum() else "-" for c in text.strip())
    while "--" in out:
        out = out.replace("--", "-")
    return out.strip("-")


def upsert_entity(con, id: str, kind: str, name: str, industry: str | None = None, **attrs) -> str:
    existing = con.execute("SELECT attrs FROM entities WHERE id = ?", [id]).fetchone()
    if existing:
        merged = json.loads(existing[0] or "{}")
        merged.update({k: v for k, v in attrs.items() if v not in (None, "")})
        con.execute(
            "UPDATE entities SET attrs = ?, industry = coalesce(industry, ?) WHERE id = ?",
            [json.dumps(merged), industry, id],
        )
    else:
        con.execute(
            "INSERT INTO entities VALUES (?, ?, ?, ?, ?)",
            [id, kind, name, industry, json.dumps({k: v for k, v in attrs.items() if v not in (None, "")})],
        )
    return id


def add_edge(con, src: str, dst: str, kind: str, *, source: str, source_ref: str | None = None,
             amount: float | None = None, date: str | None = None, cycle: int | None = None,
             confidence: float = 1.0, **attrs) -> None:
    key = "|".join(str(x) for x in (src, dst, kind, source, source_ref, amount, date))
    if date is None and cycle is not None:  # undated yearly totals: one edge per year
        key += f"|cycle={cycle}"
    if attrs.get("sub_id"):  # FEC transaction id: two identical gifts on one page are still two gifts
        key += "|" + str(attrs["sub_id"])
    edge_id = hashlib.sha1(key.encode()).hexdigest()
    con.execute(
        """INSERT INTO edges (src, dst, kind, amount, date, cycle, source, source_ref, confidence, attrs, edge_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (edge_id) DO NOTHING""",
        [src, dst, kind, amount, date, cycle, source, source_ref, confidence,
         json.dumps(attrs) if attrs else None, edge_id],
    )


def save_raw(con, source: str, request: str, body) -> None:
    con.execute("INSERT INTO raw (source, request, body) VALUES (?, ?, ?)", [source, request, json.dumps(body)])

"""Export the database as an aggregated graph (web/graph.json) for the browser view."""
from __future__ import annotations

import json
from pathlib import Path

AGG_SQL = """
SELECT src, dst, kind,
       sum(amount)                      AS amount,
       count(*)                         AS n,
       min(date)                        AS first_date,
       max(date)                        AS last_date,
       list(DISTINCT source)            AS sources,
       list(source_ref ORDER BY amount DESC NULLS LAST)[1:5] AS refs,
       min(confidence)                  AS confidence
FROM edges
WHERE (? IS NULL OR cycle IS NULL OR cycle = ?)
GROUP BY src, dst, kind
"""


def build(con, cycle: int | None = None, min_amount: float = 0) -> dict:
    rows = con.execute(AGG_SQL, [cycle, cycle]).fetchall()
    cols = [d[0] for d in con.description]
    edges = [dict(zip(cols, r)) for r in rows]
    edges = [e for e in edges if e["amount"] is None or e["amount"] >= min_amount]
    ids = {e["src"] for e in edges} | {e["dst"] for e in edges}
    nodes = []
    if ids:
        q = "SELECT id, kind, name, industry, attrs FROM entities WHERE id IN (SELECT unnest(?))"
        for id_, kind, name, industry, attrs in con.execute(q, [list(ids)]).fetchall():
            nodes.append({"id": id_, "kind": kind, "name": name, "industry": industry,
                          "attrs": json.loads(attrs or "{}")})
    known = {n["id"] for n in nodes}
    edges = [e for e in edges if e["src"] in known and e["dst"] in known]
    for e in edges:
        for k in ("first_date", "last_date"):
            e[k] = str(e[k]) if e[k] else None
    from . import insights
    return {"nodes": nodes, "edges": edges, "cycle": cycle, "insights": insights.compute(con)}


def write(con, out: Path, cycle: int | None = None, min_amount: float = 0, html: Path | None = None) -> dict:
    graph = build(con, cycle, min_amount)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(graph, default=str)
    out.write_text(data)
    if html:
        # One file that opens without a web server: the viewer with the graph inlined.
        page = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text()
        inline = "<script>window.GRAPH = " + data.replace("</", "<\\/") + ";</script>\n<script>\nconst KIND_COLORS"
        page = page.replace("<script>\nconst KIND_COLORS", inline, 1)
        html.parent.mkdir(parents=True, exist_ok=True)
        html.write_text(page)
    return {"nodes": len(graph["nodes"]), "edges": len(graph["edges"]), "findings": len(graph["insights"])}

# power-map

A private, non-commercial research tool that maps money between industries and US politics using public records only. The first slice traces **defense contractors** to their PACs, executives' donations, lobbying and federal contracts. The scoping plan lives in the project's Claude Doc "Money flow power map: scoping plan".

## Status

- Storage, seed list, loaders for FEC, LDA.gov and USAspending, graph export and a browser view are written.
- Offline tests pass (`pytest`). **The loaders have not yet run against the live APIs**: the build environment could not reach those hosts. The field names follow each API's documentation and may need small fixes on the first real run.

## Run it

```bash
pip install -r requirements.txt
export FEC_API_KEY=...   # free key from https://api.data.gov/signup/ (DEMO_KEY works for a tiny test)
export LDA_API_KEY=...   # optional, free from LDA.gov; raises the limit from 15 to 120 requests/min

python -m powermap load --industry defense --cycle 2024 --only lockheed --max-pages 2   # small test
python -m powermap load --industry defense --cycle 2024                                 # full seed list
python -m powermap stats
python -m powermap export
cd web && python -m http.server 8000   # open http://localhost:8000
```

Data lands in `data/powermap.duckdb` (git-ignored). Every raw API response is kept in the `raw` table.

## Layout

| Path | What it does |
| --- | --- |
| `seeds/defense_companies.csv` | 28 defense companies, including US arms of foreign parents (BAE, Leonardo DRS, Rolls-Royce, Thales) |
| `powermap/db.py` | DuckDB schema: `entities`, `edges` (each with source, filing reference and confidence), `raw` |
| `powermap/loaders/fec.py` | Company PACs (matched by name), their contributions to committees and candidates, executive-occupation donations over $1,000 |
| `powermap/loaders/lda.py` | LD-2 lobbying filings by client: firm, spend, issues, agencies, lobbyists, revolving-door positions, foreign entities |
| `powermap/loaders/usaspending.py` | Largest contract awards per company and fiscal year, agency → company |
| `powermap/export.py` | Aggregates edges into `web/graph.json` |
| `web/index.html` | Cytoscape.js network view with filters, search and per-node detail linking to filings |

## Ground rules

- Public records only; every edge cites its filing.
- Same code for every company, party and group.
- Name-matched or inferred links carry confidence below 1 and show dashed.
- A donation next to a contract is shown side by side, never as cause and effect.

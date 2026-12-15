# power-map

A private, non-commercial research tool that maps money between industries and US politics using public records only. The first slice traces **defense contractors** to their PACs, executives' donations, lobbying and federal contracts. The scoping plan lives in the project's Claude Doc "Money flow power map: scoping plan".

## Status

- First real load done on 2026-12-15 for the 2025–26 cycle: FEC bulk files (PAC contributions), LDA.gov (lobbying, 2025 and 2026), USAspending (contract obligations, FY2025 and FY2026).
- Not yet loaded: executives' personal donations and leadership-PAC sponsors. Both need a free FEC API key (the shared `DEMO_KEY` is rate-limited to almost nothing). Foreign-entity disclosures live on LD-1 registrations, which the LDA loader doesn't read yet.

## Run it

```bash
pip install -r requirements.txt
export LDA_API_KEY=...   # optional, free from LDA.gov; raises the limit from 15 to 120 requests/min
export FEC_API_KEY=...   # optional, free from https://api.data.gov/signup/; only for fec_people and fec_sponsors

python -m powermap load --cycle 2026 --sources fec,lda,usaspending        # about 30 minutes, mostly LDA's rate limit
python -m powermap load --cycle 2026 --sources fec_people,fec_sponsors    # needs FEC_API_KEY
python -m powermap stats
python -m powermap export --html out/defense-power-map.html             # one file that opens without a server
cd web && python -m http.server 8000                                      # or serve web/ with graph.json
```

Data lands in `data/powermap.duckdb` (git-ignored). FEC bulk zips are cached in `data/fec_bulk/`. Every API response is kept in the `raw` table.

### How names are matched

`seeds/defense_companies.csv` gives each company `aliases` (matched as whole words against LDA client names and FEC connected-organization names), `exclude` terms (e.g. Parsons excludes "Brinckerhoff"), and optional `contract_names` for USAspending when subsidiaries file under names that don't carry the parent's (Leonardo DRS). A PAC that names the company as its connected organization on Form 1 gets confidence 1.0; a name-only match gets 0.8.

### What the numbers mean

- **Contributions**: each company PAC's gifts to campaigns, leadership PACs, party committees and other PACs in the cycle, from the FEC committee-to-committee file. Memo entries are skipped.
- **Lobbying**: income (outside firms) or expenses (in-house) per quarterly LD-2 report; only the latest amendment of each report counts.
- **Contracts**: dollars obligated during each fiscal year, by awarding sub-agency, not lifetime contract value. Joint ventures whose name contains the company (e.g. the Raytheon/Lockheed Javelin JV) count for that company.

## Layout

| Path | What it does |
| --- | --- |
| `seeds/defense_companies.csv` | 28 defense companies, including US arms of foreign parents (BAE, Leonardo DRS, Rolls-Royce, Thales) |
| `powermap/db.py` | DuckDB schema: `entities`, `edges` (each with source, filing reference and confidence), `raw` |
| `powermap/loaders/fec_bulk.py` | Company PACs (Form 1 connected organization) and their contributions, from FEC bulk files, no key |
| `powermap/loaders/fec.py` | API extras that need a key: executives' donations over $1,000, leadership-PAC sponsors |
| `powermap/loaders/lda.py` | LD-2 lobbying filings by client: firm, spend, issues, agencies, lobbyists, revolving-door positions, foreign entities |
| `powermap/loaders/usaspending.py` | Contract obligations per company, fiscal year and awarding sub-agency; largest awards kept on the company |
| `powermap/loaders/sec.py` | Company profiles from SEC EDGAR: legal name, headquarters, latest revenue, latest 10-K |
| `powermap/loaders/congress.py` | Matches candidates to sitting members and adds their committee seats (unitedstates/congress-legislators) |
| `seeds/defense_profiles.csv` | Plain-language "who they are" summaries for each company and foreign parent, each with a source |
| `powermap/insights.py` | Findings computed from the data (committee concentration, shared lobbying firms, revolving door, ...), each listing the nodes that show it |
| `powermap/export.py` | Aggregates edges and findings into `web/graph.json` (and optionally one HTML file) |
| `web/index.html` | Cytoscape.js network view: Findings list (each opens its own left-to-right sub-network), filters, search, and an About panel per node linking to filings |

## Ground rules

- Public records only; every edge cites its filing.
- Same code for every company, party and group.
- Name-matched or inferred links carry confidence below 1 and show dashed.
- A donation next to a contract is shown side by side, never as cause and effect.

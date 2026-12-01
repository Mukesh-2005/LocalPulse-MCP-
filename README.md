# Neelankarai Leads

Finds local businesses around a locality (first: Neelankarai, Chennai, 10 km) from free sources,
removes duplicates and chains, and lists the ones that look like they need digital services.
Free tools only: Python, SQLite, GitHub Actions. MCP is an optional last layer.

## Status
1. Done: database, importers, duplicate matching across sources, chain filter, lead list, CLI, tests.
2. Done: fetchers. Overture via DuckDB (needs `pip install duckdb`), OSM from the Geofabrik regional file
   (pure Python reader, no compiled dependencies).
3. Done: website checker (`python -m leads check-websites`). Checks listed websites (working / broken / unclear)
   and looks for hidden ones by guessing domains from the business name. A guess is accepted only with evidence:
   the business's phone number on the page (confirmed) or its name plus a Chennai-area word (possible, flagged for
   a human look). "None found" means none found by this method, not that no website exists: in a test on
   businesses whose real website is known, the guesser found only about 1 in 5 of them.
4. Done: scoring (`python -m leads leads --top 50`). Each lead gets a score and a plain-language reason for every
   point (broken website, no website, social page, mobile number, in both sources, business type, data
   confidence, distance). Weights are starting guesses in `config/scoring.json`: tune them from real outcomes.
5. Done: report (`python -m leads report`; add `--post` inside GitHub Actions to post it as an Issue). The first
   report is a baseline, not "new"; later reports list only leads that were not in the previous report.
6. Done and run on GitHub: `.github/workflows/weekly.yml` (Monday 08:00 IST: fetch, import, website check,
   post the report as an Issue, save the database to the private `data` branch, open an Issue if anything fails)
   and `connectivity-check.yml` (a one-off check). Both have been run by hand successfully. The first run that
   fires on the schedule is Monday 7 December 2026.
7. Done: read-only MCP server (`python -m leads mcp`), so Claude can answer questions about the leads. See below.

## Use
```
python -m leads update                 # fetch + import + match, both sources (the weekly job)
python -m leads stats
python -m leads leads --out data/leads.csv

# or step by step
python -m leads fetch --source overture            # needs duckdb
python -m leads fetch --source osm                 # downloads ~560 MB once, cached in data/cache
python -m leads fetch --source osm --pbf-file <local .osm.pbf>
python -m leads import --source osm --file data/raw/osm_neelankarai.json
python -m leads match
python -m unittest discover -s tests
```
Freshness: each fetch writes a `.meta.json` next to its output (source date, age, `stale` flag) and warns when
the OSM extract is older than 4 days or the Overture release older than 60 days (limits in `config/localities.json`).

## Rules built in
- Identity of a record = (source, source id). Re-importing the same file creates 0 new records and keeps `first_seen_at`.
- "New" means *new to our database*, not "newly opened".
- A partial import (fewer records than the floor in `config/localities.json`) is refused and writes nothing.
- Records that disappear are marked `missing_since`, never deleted.
- A Facebook/Instagram/directory/platform link is not a website. "No website found (unverified)" means the
  checker found none, not that none exists.
- Chains: excluded via brand tag, a name shared by 3+ businesses, a website shared by 3+ businesses, or
  `config/chains.txt`.
- Category filter: `config/lead_categories.txt`.

## Results and limits (as of 1 December 2026)
Measured, not promised:
- **First full run on GitHub:** 1,645 leads for Neelankarai (10 km): 267 with a broken listed website, 1,275 with no
  website found (unverified), 103 with a possible website to check by hand. The weekly report is posted as an Issue.
- **Checks done:** a hand-check of 20 sample leads found all 20 were real businesses, but 5 or 6 already had websites
  the data missed. 39 of 40 sampled "dead domain" verdicts were confirmed on a second DNS resolver. About 120
  automated tests pass.
- **Limits:** the website guesser finds only about 1 in 5 existing websites (58% of real domains cannot be derived from
  the business name), so "no website found" is a shortlist to verify. "New" means new to our database; neither
  source records when a business opened. Source map positions are approximate. Scoring weights are starting
  estimates, not measured results. Only Neelankarai has been tested; other areas are one entry in
  `config/localities.json` but untested.

## Data and privacy
`data/` holds business phone numbers (personal data under India's DPDP Act). It is git-ignored.
Keep any repository holding this private. Note that the `data` branch (the database) and the report Issues also
contain phone numbers.

## Attribution
Contains data from OpenStreetMap, (c) OpenStreetMap contributors, under the ODbL (openstreetmap.org/copyright).
Contains data from Overture Maps Foundation (overturemaps.org), mostly CDLA-Permissive-2.0; some records are Apache-2.0 or CC0.
Check each record's license field before redistributing the data.

## Deployment (GitHub Actions)
1. Keep the repository **private** (the database holds business phone numbers).
2. Settings > Actions > General > Workflow permissions: **Read and write permissions**.
3. Actions tab > "Connectivity check" > Run workflow. All three steps should pass (and it posts one test Issue).
4. Actions tab > "Weekly lead run" > Run workflow. In practice a run takes about 15 minutes. After the website-check
   rules change, the next run re-checks older results and takes longer (use the `web_minutes` box, e.g. 60). The report is
   held back until at least 98% of candidates have had a website check.
5. After that it runs by itself every Monday at 02:30 UTC (08:00 IST). GitHub may start it late; the next run
   catches up on anything missed. The database lives on the `data` branch (file `leads.db`).
Free private-repo allowance is 2,000 Actions minutes a month; a weekly run uses a small part of it.

## MCP server (ask Claude about the leads)
Read-only. Three tools: `lead_stats`, `search_leads` (filter by words, business type, website status, score), and
`lead_details` (everything about one business, including why it is not a lead). Phone numbers are left out of
results unless `include_phone` is asked for. Nothing can change the database. The weekly job never uses it.

1. Get the latest database from the private `data` branch:
   `git fetch origin data` then `git show origin/data:leads.db > data/leads.db`
2. Register it with Claude Code (paths are examples; use your own):
   `claude mcp add neelankarai-leads -e LEADS_DB=C:/path/to/data/leads.db -e PYTHONPATH=C:/path/to/neelankarai-leads -- python -m leads mcp`
3. Ask things like: "How many leads have a broken website?", "Show dental clinics with no website found",
   "Why is <business name> not a lead?"

The server is hand-written (no third-party packages) because the official `mcp` package needs compiled code that
some locked-down Windows machines block. It was checked against a real Claude Code session. If the protocol
changes, the official SDK can replace `leads/mcp_server.py`; `leads/queries.py` would not change.

## Searching the leads without any AI (free)
Both use the same query code as the MCP server and need only Python.
```
python -m leads --db data/leads_github.db search dental --website none --limit 10
python -m leads --db data/leads_github.db details "Yash Dental"
python -m leads --db data/leads_github.db html          # writes data/leads.html: open it in a browser
```
`html` makes one self-contained page with a search box and filters (website status, minimum score). Phone numbers
are left out unless you add `--phones`; a page with phone numbers is personal data, so keep it private.
Get the latest database with `git fetch origin data` then `git show origin/data:leads.db > data/leads_github.db`.

## What counts as the business's own website
- **Not their own website:** social pages, directories, booking and shopping platforms, link shorteners, any Google
  page (except Google Sites), Wikipedia, and small-business listing vendors. The list is `NON_OWN_HOSTS` in
  `leads/normalize.py`. A business whose only "website" is one of these is treated as having no website.
- **Shared brand sites:** a site used by 3 or more different businesses is a chain's store pages, so those businesses
  are flagged as chains. Free site builders (`name.wixsite.com`, `name.blogspot.com`) are grouped by the full host, so
  each business there still counts as having its own website. Exceptions go in `config/shared_hosts_ok.txt`.
- **Brand-controlled names:** `config/chains.txt` (a line starting with `^` must match the start of the name, e.g. `^OYO`).
- **Audit it:** `python -m leads --db <db> domains` lists the shared sites and the platform pages with their counts.
- **When the rules change** the checker re-checks older results on the next run (`CHECKER_VERSION` in `webcheck.py`).

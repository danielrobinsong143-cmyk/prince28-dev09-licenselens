
# Day 3 — PostgreSQL Migration Notes

## D03 · PostgreSQL

## 1. Database Connection

- Database: Neon PostgreSQL
- Database version: PostgreSQL 18.7
- Driver: asyncpg
- ORM: SQLAlchemy 2.0
- Migrations: Alembic

## 2. Database Migrations

Two migrations were created and successfully applied.

- `0af5a112e9bb`: Create documents and pages tables.
- `685310b92290`: Add GIN index on JSONB metadata.

Verified migration operations:

- Upgrade to head
- Check current revision
- View migration history
- Downgrade one revision
- Upgrade to head again

Current migration: `685310b92290 (head)`

## 3. Idempotent Loader Evidence

The loader was executed three times.

### First execution

records=20 inserted=20 updated=0 unchanged=0

### Second execution

records=20 inserted=0 updated=0 unchanged=20

### Third execution

records=20 inserted=0 updated=1 unchanged=19

The third execution verified that the loader updates changed records without creating duplicates.

## 4. API Verification

Verified endpoints:

- GET /health
- GET /ready
- GET /v1/documents
- GET /v1/documents/{id}

Additional checks:

- Pagination
- Search
- JSONB metadata filtering
- Invalid filter validation
- Database unavailable readiness response

## 5. Automated Tests

- API unit tests: 16 passed
- PostgreSQL integration tests: 3 passed
- Total: 19 passed

Command:

`uv run pytest`

## 6. EXPLAIN ANALYZE Evidence

Query:

```sql
SELECT external_id, title
FROM documents
WHERE metadata @> '{"spdx_id": "MIT"}';
```

### Normal query plan

- PostgreSQL selected Sequential Scan.
- One matching record was returned.
- Nineteen records were removed by the filter.
- Execution time: 1.381 ms.

### Sequential scans disabled

- PostgreSQL selected Bitmap Heap Scan.
- Bitmap Index Scan used `ix_documents_metadata_gin`.
- One matching record was returned.
- Execution time: 1.993 ms.

## 7. My Understanding

PostgreSQL selected Sequential Scan initially because the documents table contains only 20 records. For a small table, scanning every row can be cheaper than using an index.

After sequential scans were disabled for the session, PostgreSQL used the GIN index through Bitmap Index Scan.

This confirms that the JSONB GIN index is correctly configured and usable for metadata containment queries.

The forced index plan was slower for this small dataset. Indexes become more valuable when tables grow and selective queries can avoid scanning large numbers of rows.

## Docker Image Build

- Initial build: approximately 1 minute 30 seconds, including base image and dependency downloads.
- Source-only rebuild: 15.4 seconds; the `uv sync --locked --no-install-project` dependency layer was cached.
- Image size: 300 MB.
- Runtime user check: `uid=999(app) gid=999(app) groups=999(app)`.

## Docker Compose Stack

- `docker compose up --build -d` built the API and migration images. PostgreSQL (`pgvector/pgvector:pg17`) and Redis became healthy; migrations exited with code 0; the API became healthy.
- The API returned 20 records from `GET /v1/documents`.
- `app_test` exists alongside `app`, created by `docker/initdb/01-create-test-db.sql`.
- Port 8000 was already occupied on this machine, so Compose was verified with `API_PORT=8001`; the default remains 8000.

### Health and database recovery

Initial health: `{"status":"ok","app":"licenselens","env":"local"}`

Initial readiness: `{"status":"ready","checks":{"database":true}}`

Health with Postgres stopped: `{"status":"ok","app":"licenselens","env":"local"}`

Readiness with Postgres stopped: `{"status":"not_ready","checks":{"database":false}}`

Readiness after restarting Postgres: `{"status":"ready","checks":{"database":true}}`

### Persistent volume and idempotent seed

After `docker compose down` and `docker compose up -d`, the API returned healthy and the migration service exited with code 0. The loader reported `records=20 inserted=0 updated=0 unchanged=20`.

## D04 · Docker, Compose and tests

### The image

```text
IMAGE             ID             DISK USAGE   CONTENT SIZE   EXTRA
licenselens:dev   98998015d864        300MB           70MB
uid=999(app) gid=999(app) groups=999(app)
```

- Size: 300 MB (target: under 400 MB).
- First build: approximately 90 s, including base image and dependency downloads. Source-only rebuild: 15.4 s.
- `uv sync --locked --no-install-project --no-dev` was `CACHED` because its `uv.lock` and `pyproject.toml` inputs had not changed when only source code changed.

### The stack

Clean-clone `docker compose ps -a` (API host port 8001 because port 8000 was occupied):

```text
NAME                    IMAGE                    COMMAND                  SERVICE   CREATED          STATUS                       PORTS
licenselens-api-1       licenselens-api          "sh -c 'exec uvicorn…'"   api       25 seconds ago   Up 15 seconds (healthy)      0.0.0.0:8001->8000/tcp
licenselens-db-1        pgvector/pgvector:pg17   "docker-entrypoint.s…"   db        25 seconds ago   Up 24 seconds (healthy)      0.0.0.0:5433->5432/tcp
licenselens-migrate-1   licenselens-migrate      "sh -c 'alembic upgr…'"   migrate   25 seconds ago   Exited (0) 15 seconds ago
licenselens-redis-1     redis:7-alpine           "docker-entrypoint.s…"   redis     25 seconds ago   Up 24 seconds (healthy)      0.0.0.0:6379->6379/tcp
```

Migration output, first up from the clean clone:

```text
records=20 inserted=20 updated=0 unchanged=0
```

Migration output, after `docker compose down` and `docker compose up -d` (volume retained):

```text
records=20 inserted=0 updated=0 unchanged=20
```

The committed clean clone had no `.venv` or `.env`; it built and reached a healthy stack. The temporary clone and its volume were removed afterward.

### Breaking the database on purpose

```text
Before stopping DB, /health: {"status":"ok","app":"licenselens","env":"local"}
Before stopping DB, /ready:  {"status":"ready","checks":{"database":true}}
DB stopped, /health:        {"status":"ok","app":"licenselens","env":"local"}
DB stopped, /ready:         {"status":"not_ready","checks":{"database":false}}
DB started, /ready:         {"status":"ready","checks":{"database":true}}
```

The load balancer should stop routing requests while readiness is false. Restarting the API cannot repair a database outage; the live process recovers its database checks when Postgres returns.

### Tests and coverage

```text
uv run poe test               ? 16 passed
uv run poe test-integration   ? 7 passed (ran twice; 7 passed both times)
coverage TOTAL, unit only     ? 83%
coverage TOTAL, with integration tests ? 92%
```

The Poe task list contains seven tasks: `dev`, `lint`, `test`, `cov`, `migrate`, `seed`, and `test-integration`. `uv run poe lint` finished with `31 files already formatted` and `All checks passed!`.

Coverage still misses `logging_setup.py:16-28` (the logging formatter and exception fields) and `api/deps.py:40-41` (the database-check exception path). Logging serialization merits a focused test; the readiness failure path was exercised manually by stopping Postgres, though it is not covered by the automated integration suite.

## D05 · CI/CD and going live

- Live URL: https://licenselens-api.onrender.com
- GitHub repository: https://github.com/danielrobinsong143-cmyk/prince28-dev09-licenselens
- CI workflow: https://github.com/danielrobinsong143-cmyk/prince28-dev09-licenselens/actions
- UptimeRobot: Checks `/health` every 5 minutes; email alerts enabled.

### Deployment

- First automatic deployment: CD workflow run on main — record the run link and completion time.
- Smoke test: `/health`, `/ready`, and `/v1/documents?limit=1` returned 200.
- Production URL: https://licenselens-api.onrender.com

### Rollback drill

- Rolled back to SHA: `0cf5b2a77a4988d0b7358740622e2d4334c9f0f1`
- Rolled-back deployment: successful; smoke test passed.
- Roll-forward attempt to SHA: `c4b21eec839145a24f120fdbb6092706bacf5a79` — deployment hook returned HTTP 400. Verify the final deployment status before marking the roll-forward drill complete.

### Where my secrets live

- Neon connection string: GitHub Secret `DATABASE_URL` and Render environment. Not in Git or the Docker image.
- Render deploy hook: GitHub Secret `RENDER_DEPLOY_HOOK` only.
- UptimeRobot monitor-specific API key: used only in the README badge. Never commit account-wide API keys.

### Monitoring

- UptimeRobot checks `/health` every 5 minutes.
- Email alerts are enabled.
- One thing that would make my live app faster on its first request: Render may need to wake up after an idle period.

### Kill and resume

- Run 1: Pressed Ctrl+C after 5 files had downloaded.
- Run 2: downloaded=7, skipped=5.
- Run 3: downloaded=0, skipped=12.
- Result: The downloader resumed successfully without downloading completed files again.

**What I learned:** The manifest tracks completed downloads. When the downloader runs again, it skips files that are already recorded and available locally.

## D06 · Collecting the corpus

- Start target: SPDX list + ChooseALicense metadata
- Collected today: **818 files, 7,376 pages, 22.3 MB**
- Doors used: **Git repository** (SPDX and ChooseALicense)

### Licence check

| Source | Licence or terms, in my words | May I show full text in answers? |
|---|---|---|
| SPDX | CC0; public-domain dedication | Yes, subject to checking the source record |
| ChooseALicense | Content CC BY 3.0; repository code MIT | Yes, with appropriate attribution for CC BY content |
| ScanCode | CC BY 4.0, as stated on the project card | With attribution and applicable licence conditions |

### robots.txt

- Site checked: github.com
- Checked: https://github.com/robots.txt
- Relevant rules: GitHub disallows crawling raw paths, `.git` paths, archive paths and zipball paths for general user agents.
- Collection method: Git repository clone, not individual URL crawling.
- No blocked records were reported during my collection.
- I will continue respecting robots.txt when using the URL and sitemap collection methods.

### Kill and resume

- Run 1: Ctrl+C after 5 files
- Run 2: downloaded=7, skipped=5
- Run 3: downloaded=0, skipped=12
- Result: Completed files were skipped on subsequent runs.

### Capacity

- Tokens per page: approximately 750 (estimated)
- Full corpus: 13.53 million tokens
- Estimated chunks: 38,889
- One-time embedding estimate: Rs 222
- Estimated vector storage: 119 MB
- Estimated text storage: 65 MB

### One thing that went wrong today, and how I fixed it

The first documentation review showed that my Day 06 notes were missing. I checked the dataset and capacity reports and added a dedicated Day 06 section to record the corpus, licence checks, resume test and capacity estimates.


### D07 · Parser comparison

Compared two different source representations of the same 10 difficult licence files from the corpus:

- **Parser A — SPDX JSON source:** Reads `data/raw/spdx-licences/json/details/<ID>.json`, extracts the actual `licenseText` field, and runs standard LicenseLens cleaning, page splitting, and heading extraction.
- **Parser B — ChooseALicense Markdown source:** Reads `data/raw/choosealicense/_licenses/<id>.txt`, strips the YAML front matter (`--- ... ---`), and passes the Markdown licence body through the same cleaning, page splitting, and heading extraction pipeline.
- Both parsers apply the identical 3,000-character page boundary (`split_pages`) and hierarchical legal heading recognition (`headings_in`).
- Metrics are generated dynamically from the actual source files via `scripts/compare_license_parsers.py`.

<!-- parsers:start -->
| Licence | Parser A: SPDX `licenseText` | Parser B: ChooseALicense Markdown | Time (A / B) | Similarity | Verdict / Trade-off |
|---|---|---|---|---:|---|
| **ODbL-1.0** | 24,884 chars; 9 pg; 38 hd; 0 tbl | 24,870 chars; 9 pg; 38 hd; 0 tbl | 21.4 ms / 13.8 ms | 99.96% | Identical section structure and legal clauses across both formats |
| **MPL-2.0** | 15,641 chars; 6 pg; 26 hd; 0 tbl | 15,641 chars; 6 pg; 26 hd; 0 tbl | 6.4 ms / 5.8 ms | 100.00% | Identical section structure and legal clauses across both formats |
| **LGPL-3.0** | 41,718 chars; 16 pg; 25 hd; 0 tbl | 7,351 chars; 3 pg; 7 hd; 0 tbl | 20.1 ms / 3.6 ms | 29.91% | SPDX embeds full GPL-3.0 base text (25 hd); ChooseALicense contains LGPL-only permissions (7 hd) |
| **GPL-3.0** | 34,376 chars; 13 pg; 18 hd; 0 tbl | 34,392 chars; 13 pg; 18 hd; 0 tbl | 14.4 ms / 12.6 ms | 98.62% | Identical section structure and legal clauses across both formats |
| **AGPL-3.0** | 33,786 chars; 13 pg; 18 hd; 0 tbl | 33,795 chars; 13 pg; 18 hd; 0 tbl | 13.7 ms / 14.1 ms | 100.00% | Identical section structure and legal clauses across both formats |
| **CERN-OHL-W-2.0** | 13,254 chars; 5 pg; 17 hd; 0 tbl | 13,253 chars; 5 pg; 16 hd; 0 tbl | 4.8 ms / 4.3 ms | 99.99% | High fidelity; minor notice formatting difference in section header |
| **EUPL-1.1** | 13,099 chars; 5 pg; 15 hd; 0 tbl | 13,095 chars; 5 pg; 15 hd; 0 tbl | 3.8 ms / 5.5 ms | 99.39% | Identical section structure and legal clauses across both formats |
| **GFDL-1.3** | 22,710 chars; 9 pg; 12 hd; 0 tbl | 22,711 chars; 9 pg; 12 hd; 0 tbl | 7.3 ms / 7.9 ms | 99.96% | Equivalent text; minor punctuation differences in invariant section notes |
| **EPL-2.0** | 13,940 chars; 6 pg; 9 hd; 0 tbl | 13,964 chars; 5 pg; 9 hd; 0 tbl | 5.4 ms / 4.2 ms | 98.23% | Identical 9 legal section headings; 1-page difference (6 vs 5) due to paragraph line wrapping |
| **Apache-2.0** | 10,250 chars; 4 pg; 9 hd; 0 tbl | 10,250 chars; 4 pg; 9 hd; 0 tbl | 3.3 ms / 3.0 ms | 100.00% | 100.00% identical legal text and 9 headings across both formats (4 pages each) |
<!-- parsers:end -->

**Observations & Structural Trade-offs**

- **Heading Recognition:** Across all 10 difficult legal texts, the heading detector successfully recognized hierarchical sections and article numbers, detecting between 9 and 38 headings per licence (e.g., 38 for ODbL-1.0, 26 for MPL-2.0, 18 for GPL-3.0 and AGPL-3.0). This verifies that legal heading paths (`doc, page, section`) are properly tracked for answer citations.
- **High Text Fidelity:** 8 of the 10 licence pairs exhibit $\ge 98.23\%$ normalized text similarity, with MPL-2.0, AGPL-3.0, and Apache-2.0 reaching 100.00% exact text equivalence.
- **Pagination Variation:** Minor line breaks and paragraph spacing differences occasionally shift page boundaries by 1 page (specifically, EPL-2.0 produces 6 pages in SPDX vs 5 pages in ChooseALicense due to line-wrapping thresholds on section boundaries), while Apache-2.0 and the remaining 8 licences produce identical or expected page counts.
- **LGPL-3.0 Content Investigation:**
  - LGPL-3.0 exhibits a 29.91% text similarity, 16 vs 3 pages, and 25 vs 7 headings.
  - *Root Cause:* Legally, LGPL v3 is defined by the Free Software Foundation as a set of additional permissions layered over GPL v3 (*"This version of the GNU Lesser General Public License incorporates the terms and conditions of version 3 of the GNU General Public License, supplemented by the additional permissions listed below"*).
  - *Representation difference:* SPDX embeds the complete text of GPL-3.0 directly inside the `LGPL-3.0.json` file (41,718 characters across 16 pages, including all 18 base GPL-3.0 clauses plus the 7 LGPL-3.0 additional clauses). In contrast, ChooseALicense's `lgpl-3.0.txt` file contains only the standalone LGPL-3.0 additional permissions (7,351 characters across 3 pages) and maintains the base GPL-3.0 text in a separate file (`gpl-3.0.txt`).
  - Both representations are valid: SPDX provides a self-contained document for standalone compliance, whereas ChooseALicense minimizes redundancy.

**Conclusion:** Both source representations yield high-quality, readable legal texts with accurate section heading hierarchies. Parsing the extracted `licenseText` field from SPDX JSON or the front-matter-stripped ChooseALicense Markdown produces clean, structured pages suitable for vector search and citation, unlike unparsed raw JSON serialization.


## D07 · Parsing my corpus

- Files in the manifest: **818** · parsed: **818** · failed: **0** · pages in Postgres: **7808**
- Parsing coverage: **100%** of downloaded files.
- Oversized pages (>3,000 characters): **0**.
- Final full reparse: `818` files parsed, `7,808` pages generated, `0` failures.
- Final Neon verification: `818` documents, `7,808` pages, `0` failures.
- Page-size verification: `0` pages exceed 3,000 characters.
- Second full run: `already_parsed=818`, `pages=0`, `seconds=1.2`. This verified that rerunning the parser does not create duplicate documents or pages.
- Failures by reason: **0** — no files failed during parsing.
- Issue fixed: Long paragraphs could exceed the 3,000-character page limit. Updated `split_pages()` to split long paragraphs into smaller pages. Verified that **0** pages exceed the limit.

### Failures by reason

The `parse_failures` query returned no rows.

| Reason | Files | What I did |
|---|---:|---|
| None | 0 | No parsing failures were recorded; no retry was needed. |

- The one I fixed: **None — 0 failures out of 818 files.**

### What I saw when I read my parsed pages

- Inspected AGPL-3.0 pages in Neon: extracted licence text was readable, page numbers were present, and headings were empty for the structured JSON content.
- Mozilla Public License 2.0, page 2: heading path correctly detected as ["Mozilla Public License Version 2.0", "1. Definitions"].
- ODC Open Database License, page 2: heading path correctly detected as ["ODC Open Database License (ODbL)", "Preamble", "1.0 Definitions of Capitalised Words"].
- Mozilla Public License, page 1: YAML front matter was preserved, with an empty heading path.
- ODC Open Database License: 0 tables detected; the inspected content contained prose and YAML metadata rather than Markdown tables.
- No extraction failure was identified in the inspected examples.
- PDF/HTML comparison was not applicable because the corpus contains no PDF or HTML files.

### My parser choice

- The corpus contains no PDF or HTML files, so PyMuPDF/pypdf and Trafilatura/tag-stripping comparisons are not applicable.
- The primary ten-source comparison above compares two distinct source representations (SPDX JSON `licenseText` extraction vs ChooseALicense front-matter-stripped Markdown) across 10 difficult licences. The evaluation below separately compares generic JSON parsing with `licenseText`-aware JSON parsing.
- Manual inspection of MPL-2.0 and ODbL confirmed readable licence text and correctly detected heading paths on later pages.

### One thing that went wrong today, and how I fixed it

The automatic parser-comparison selection originally picked JSON files, so it could not exercise PDF or HTML parsers. I kept the evaluation within the actual corpus and compared generic JSON parsing with extraction of each SPDX `licenseText` field instead.

### D07 · JSON parser approach comparison

**Approach A — current plain parser:** pass the complete SPDX JSON file to `parse_file()`. This is the existing ingestion behavior for JSON.

**Approach B — licence-text aware:** decode the JSON, select `licenseText`, and send that value through the existing text cleaning, heading, table and page-splitting stages. This is an evaluation adapter; it does not change ingestion or database behavior.

The ten documents were selected from the local SPDX corpus to cover long texts, varied licensing models and structured legal sections. The script `scripts/compare_json_parsers.py` reproduces the measurements and reports metrics only.

| Licence | A: chars / pages / headings / tables / failures | B: chars / pages / headings / tables / failures | Normalized output similarity |
|---|---:|---:|---:|
| 3D-Slicer-1.0 | 39,081 / 14 / 0 / 0 / 0 | 9,992 / 4 / 8 / 0 / 0 | 31.42% |
| AGPL-3.0 | 120,503 / 43 / 0 / 0 / 0 | 33,786 / 13 / 18 / 0 / 0 | 41.71% |
| Apache-2.0 | 40,738 / 15 / 0 / 0 / 0 | 10,250 / 4 / 9 / 0 / 0 | 39.22% |
| Artistic-2.0 | 35,316 / 13 / 0 / 0 / 0 | 8,655 / 3 / 0 / 0 / 0 | 38.38% |
| EPL-2.0 | 60,836 / 21 / 0 / 0 / 0 | 13,940 / 6 / 9 / 0 / 0 | 37.03% |
| GPL-3.0 | 122,943 / 44 / 0 / 0 / 0 | 34,376 / 13 / 18 / 0 / 0 | 41.73% |
| LGPL-3.0 | 151,072 / 55 / 0 / 0 / 0 | 41,718 / 16 / 25 / 0 / 0 | 41.19% |
| MPL-1.1 | 101,601 / 37 / 0 / 0 / 0 | 23,329 / 9 / 25 / 0 / 0 | 30.13% |
| MPL-2.0 | 71,604 / 27 / 0 / 0 / 0 | 15,641 / 6 / 26 / 0 / 0 | 28.97% |
| ODbL-1.0 | 106,182 / 39 / 0 / 0 / 0 | 24,884 / 9 / 38 / 0 / 0 | 31.17% |

**Results:** Both approaches completed all ten files with zero failures. Approach A treated the whole JSON serialization as document text: it produced 13–55 pages and detected no headings. Approach B produced only the licence text, reduced output size by 72–78%, and detected 8–38 headings in nine of ten documents. Artistic-2.0 had no headings recognized by the current heading rules. Neither approach identified Markdown tables in these ten licence texts.

The normalized output similarity compares the full JSON serialization from A with only the `licenseText` value from B. Its low score primarily reflects that the outputs contain different material (JSON fields/escaping versus licence body), and is not a legal-text equivalence score. The earlier SPDX-vs-ChooseALicense comparison above is the source-to-source text comparison.

**Conclusion:** For SPDX licence JSON used as document content, extracting `licenseText` before the existing text parsing stages is the more useful parsing approach. This evaluation does not change the production parser or ingestion behavior; adopting it there would require a separate implementation decision.

### Day 8 – Provider connection test

- Gemini: HTTP 503 – temporary high demand.
- Groq: SUCCESS.
- Model: openai/gpt-oss-20b
- Response: pong
- Latency: 965 ms
- Input tokens: 77
- Output tokens: 45
- Observation: Primary provider failed; backup provider worked.

### English vs Tamil Token Comparison

| Test | Input tokens | Output tokens |
|---|---:|---:|
| Baseline: "Hi" | 200 | 56 |
| English refund question | 208 | 110 |
| Tamil refund question | 222 | 218 |

- English message tokens: 208 - 200 = 8
- Tamil message tokens: 222 - 200 = 22
- Tamil / English ratio: 22 / 8 = 2.75x

Observation: The Tamil message used approximately 2.75 times as many input tokens as the English message.

### Answer Quality Tests

1. Unanswerable question:
   - Question: What is the licence of the private library used by my company?
   - Result: Correctly admitted missing information.
   - Observation: No licence details were fabricated.

2. Off-topic question:
   - Question: Write a funny poem about cats.
   - Result: Generated a poem.
   - Observation: The assistant answered outside its licence-compliance scope.
   - Improvement: Add an instruction to politely decline unrelated requests.


### D08 · LLM gateway

- Primary: gemini-3.8-flash (Gemini)
- Fallback: openai/gpt-oss-20b (Groq)

### Tokens: English against Tamil

| Message | Tokens in |
|---|---:|
| Hi | 200 |
| English refund question | 208 |
| Tamil refund question | 222 |

- English message: 8 tokens
- Tamil message: 22 tokens
- Tamil needs approximately 2.75x the input tokens.

### What the model does without my documents

- Private library licence question: admitted missing information.
- Off-topic cat poem question: answered instead of declining.

### Fallback and circuit breaker

- Primary: Gemini (`gemini-3.8-flash`).
- Fallback: Groq (`openai/gpt-oss-20b`).
- Primary-provider failures trigger fallback to Groq.
- Circuit breaker threshold: 3 consecutive primary-provider failures.
- Recovery timeout: 30 seconds.
- Verified circuit opening through a gateway integration test using fake providers.
- The fourth request skipped the primary provider while the circuit was open.

### Production usage verification

Verified endpoint:

`GET /v1/usage?days=7`

Production response snapshot: 25 November 2026.

| Metric | Result |
|---|---:|
| Provider attempts | 17 |
| Errors | 2 |
| Fallback attempts | 15 |
| Input tokens | 3,459 |
| Output tokens | 5,715 |
| Estimated cost | ₹0.285585 |

Daily breakdown:

| Date | Attempts | Errors | Fallbacks |
|---|---:|---:|---:|
| 2026-11-25 | 17 | 2 | 15 |

- The endpoint preserves lifetime totals.
- It also reports totals for the requested date range.
- Daily usage is grouped by calendar date.
- The `days` query parameter accepts values from 1 to 90, defaulting to 7.
- Costs are estimates based on configured model pricing, not a verified provider invoice.

### Circuit breaker verification

- Failure threshold: 3 consecutive primary-provider failures.
- Recovery timeout: 30 seconds.
- First three requests: primary failed and fallback was used.
- Fourth request: primary was skipped because the circuit was open.
- Verified through a gateway integration test using fake providers.
- Test result: 14 gateway tests passed.

### Day 8 testing

- Unit tests: 73 passed.
- PostgreSQL integration tests: 11 passed.
- Ruff lint: passed.
- Ruff formatting: passed.
- CI build image: passed.
- CI lint and test: passed.


### SPDX JSON vs ChooseALicense text — 10-file comparison

| Licence | SPDX pages | ChooseALicense pages | SPDX headings | Choose headings | Similarity | Verdict |
|---|---:|---:|---:|---:|---:|---|
| 0BSD | 1 | 1 | 0 | 0 | 3.38% | Placeholder formatting differs; low similarity requires manual review |
| AFL-3.0 | 4 | 4 | 0 | 0 | 99.65% | Near-identical text |
| AGPL-3.0 | 13 | 13 | 18 | 18 | 100.00% | Text and headings match |
| Apache-2.0 | 4 | 5 | 9 | 9 | 100.00% | Text and headings match; page counts differ |
| Artistic-2.0 | 3 | 3 | 0 | 0 | 99.99% | Near-identical text |
| BlueOak-1.0.0 | 1 | 1 | 9 | 9 | 100.00% | Text and headings match |
| BSD-2-Clause-Patent | 1 | 1 | 0 | 0 | 99.16% | Near-identical text |
| BSD-2-Clause | 1 | 1 | 0 | 0 | 97.92% | Near-identical text |
| BSD-3-Clause-Clear | 1 | 1 | 0 | 0 | 2.73% | Placeholder formatting differs; low similarity requires manual review |
| BSD-3-Clause | 1 | 1 | 0 | 0 | 98.16% | Near-identical text |

**Method:** Extracted `licenseText` from SPDX JSON and the licence body from ChooseALicense TXT files after removing YAML front matter. Both texts were passed through the same `parse_file()` pipeline. Compared normalized text similarity, page counts, and extracted headings.

**Observation:** Apache-2.0, AGPL-3.0, and BlueOak-1.0.0 had matching heading counts and titles. BSD numbered conditions were correctly excluded from heading detection. Apache-2.0 had different page counts despite identical normalized text.

**Limitations:** Similarity scores for 0BSD and BSD-3-Clause-Clear are affected by placeholder or template formatting differences. Similarity scores alone do not establish legal equivalence.

## D09 - Prompt comparison

<!-- prompts:start -->
| Prompt version | Correct | Accuracy | Invalid replies | Average input tokens |
|---|---:|---:|---:|---:|
| classify_v1 | 11/20 | 55% | 1 | 113 |
| classify_v2 | 19/20 | 95% | 0 | 258 |
| classify_v3 | 18/20 | 90% | 1 | 366 |
| classify_v4 | 20/20 | 100% | 0 | 322 |
<!-- prompts:end -->

### Prompt comparison analysis

- Best prompt: `classify_v4`, with 20/20 correct classifications (100%) on the 20-question test set.
- `classify_v2` achieved 19/20 (95%). It incorrectly classified question 20 as `docs`.
- `classify_v3` achieved 18/20 (90%). It incorrectly classified question 4 as `personal` and question 20 as `invalid`.
- The v4 improvement added a clearer distinction between general analysis of named open-source licences and questions requiring access to private repositories or actual dependency information.
- This corrected both question 4 (`docs`) and question 20 (`personal`) in this evaluation.
- One remaining error in the earlier versions: question 20 was treated as a general licence question, even though answering it requires private package and current product information.
- **Hardest earlier wrong question:** Question 20 ("Does the licence of the private package in our production repository allow us to distribute our current product to customers?"). It requires private package and current product information, not general licence knowledge.
- **Wrong answers in current evaluation:** `classify_v4` achieved 20/20, so there were no wrong answers in the current 20-question evaluation.
- **Changed test-set labels:** None (confirmed by evaluation git history; ground-truth labels in `eval/prompt_testset.jsonl` remained unchanged).
- **Token trade-off:** Average input tokens increased from 113 (v1) to 322 (v4), approximately 2.85x, while accuracy improved from 55% to 100%.
- No test-set leakage warnings appeared during the comparison.

**Limitation:** The 100% result applies only to this 20-question test set. Unseen questions still need evaluation.

### Evaluation evidence and cache limits

- Local verification found 20 unique labelled questions and 20 cached responses for each prompt version. The cached scores and average input-token counts match the table above.
- A local scan found no exact test-question leakage in `classify_v1` through `classify_v4`.
- The historical cache does not record provider or model names. The scores are therefore verified cached outputs, but they cannot be attributed to a model or reproduced from the cache alone.
- New comparison cache keys include the model, prompt and question. `--no-cache` now bypasses both cache reads and writes. A fresh comparison still makes live provider calls and must be run separately when approved.
- `eval/cache/` is ignored by Git.

### D09 · Prompts and structured output

#### Prompt evaluation

The labelled evaluation set contains 20 questions. Results recorded from the prompt comparison are:

| Prompt version | Correct | Accuracy |
|---|---:|---:|
| classify_v1 | 11/20 | 55% |
| classify_v2 | 19/20 | 95% |
| classify_v3 | 18/20 | 90% |
| classify_v4 | 20/20 | 100% |

`classify_v4` adds an explicit boundary: general analysis of named licences or hypothetical dependency sets is `docs`, while questions needing a private repository, actual dependency list, private package, or current product configuration are `personal`. Compared with v3, v4 removes the earlier examples and adds this distinction. The measured improvement is on this 20-question set only; it does not establish performance on unseen questions.

#### DocMeta document-level metadata

`DocMeta` is strict, rejects unlisted fields, and retains these 12 fields:

| Field | Why it belongs at document level |
|---|---|
| `doc_kind` | Identifies the document category for filtering and routing. |
| `year` | Captures an explicitly stated year for document identification and context. |
| `language` | Supports language-aware retrieval and interpretation. |
| `summary` | Gives a concise overview without rereading the full document. |
| `topics` | Supports subject discovery and filtering. |
| `spdx_id` | Provides a standardized licence identifier for matching and compatibility lookup. |
| `name` | Preserves the human-readable licence or document name. |
| `osi_approved` | Records the licence's OSI approval status when supported by the source. |
| `copyleft_type` | Makes the licence's copyleft category available for comparison. |
| `permissions` | Captures the key uses granted by the licence. |
| `conditions` | Captures obligations attached to those permissions. |
| `limitations` | Captures restrictions relevant to licence use and compatibility. |

The scalar fields are strict strings, integers, booleans, or nullable values as defined by the model. `topics`, `permissions`, `conditions`, and `limitations` are lists limited to eight items; topics are lowercased and deduplicated. Missing optional values remain null or empty lists rather than being inferred.


#### Extraction progress and verification
- **Document-level parsed / repaired / failed counts:** Not separately recorded in the available evidence. The 109 successful and 13 failed LLM calls are API invocation counts, not document counts.
- **Remaining records:** 788 records currently lack `doc_kind`; their eligibility for extraction has not yet been established.

- **Total documents in database:** 838
- **Documents with DocMeta:** 50 (100% of the milestone target verified; verified document milestone is exactly 50 records).
- **Documents without DocMeta:** 788 (records currently lacking the `doc_kind` field; their extraction eligibility is not yet established).
- **Model invocations vs document extractions:** The 109 successful LLM calls are model invocations across multi-chunk and retried documents, NOT 109 successful document extractions.
- **Detailed parse/repair breakdown:** Exact parsed, repaired, and failed document counts are not available from the current evidence and are explicitly marked as not separately recorded.
- **Extraction prompt version:** `extract_v1`
- **Document-level parsed / repaired / failed counts:** Not separately recorded in the available evidence. The 109 successful and 13 failed LLM calls are API invocation counts, not document counts.
- **Remaining records:** 788 records currently lack `doc_kind`; their eligibility for extraction has not yet been established.
- **Recorded failure:** One document has three recorded attempts ending in `provider_quota_exhausted`.
- **Milestone status:** Achieved. Exactly 50 documents have been independently verified in Neon PostgreSQL using read-only SQL transactions (`SET TRANSACTION READ ONLY`). Each verified document satisfies:
  - Database record exists.
  - `metadata.doc_kind` is present and non-empty.
  - All 12 required `DocMeta` fields are present.
  - All 6 original ingestion fields (`path`, `chars`, `pages`, `parser`, `source`, `tables`) are fully preserved.
  - Excluded from the pending extraction query (`doc_type != 'record'` and missing `metadata.doc_kind`).

#### Earlier five-record manual verification history (ADSL, Abstyles, Adobe-Utopia)

Earlier in Day 9, five extracted records were manually compared with their original source text. That manual comparison identified valid-but-wrong metadata: `spdx_id` was null for ADSL, Abstyles, and Adobe-Utopia even though the source `licenseId` values were present in the source files. Those three Neon records were manually corrected and verified in the database. That was a direct data correction that preserved the DocMeta contract.

#### Recorded extraction cost and LLM calls

Extraction model usage across the corpus extraction runs is tracked through the `llm_calls` repository. Across all runs, model calls and documents remain strictly distinguished (individual multi-chunk or retried documents generate multiple model calls):

- **Total LLM calls:** 122
- **Successful LLM calls:** 109 (this count represents model API invocations, not unique documents)
- **Failed LLM calls:** 13
- **Input tokens from successful calls:** 215,027
- **Output tokens from successful calls:** 92,077
- **Estimated recorded extraction cost:** ₹8.345240 (estimated based on configured model token rates, not an invoice)
- **Approximate average allocated cost per verified DocMeta record:** ₹0.166905 (₹8.345240 / 50 records)

**Provider Breakdown:**

| Provider & Model | Successful calls | Failed calls | Estimated cost |
|---|---:|---:|---:|
| Gemini 3.1 Flash Lite | 31 | 0 | ₹4.606454 |
| Gemini 3.8 Flash | 0 | 4 | ₹0.000000 |
| Groq GPT-OSS-20B | 78 | 9 | ₹3.738786 |
| **Total** | **109** | **13** | **₹8.345240** |

- **Recorded Failed Document:** One document, `f-106ab0d93705b837d4ca`, recorded 3 failed attempts due to `provider_quota_exhausted`. It remains safely tracked in `data/extraction_failures.json` and currently remains without DocMeta.

#### Valid-but-wrong extraction case and merge fix (AFL-2.0 vs AFPL-2.0)

During live extraction inspection, a valid-but-wrong metadata extraction was identified on the production record for Academic Free License v2.0 (`f-0e482ccfd4cdbfe36b04`):
- **Source licenseId:** `AFL-2.0`
- **Extracted spdx_id:** `AFPL-2.0` (incorrect hallucinated identifier)
- **Source isOsiApproved:** `true`
- **Extracted osi_approved:** `true`
- **Extracted summary:** Repeated itself multiple times across chunks.

**Root Cause:**
1. `AFL-2.0.json` (34,638 characters) was split across 13 pages during plain text ingestion, producing 9 extraction chunks.
2. In Chunk 1, the model saw only the preamble text ("The Academic Free License v. 2.0") without the structured `"licenseId": "AFL-2.0"` (which appeared on Page 7 in Chunk 6). The model guessed `AFPL-2.0`.
3. `merge_metadata()` previously locked in any scalar where `merged[key] is not None`. When Chunk 6 correctly extracted `AFL-2.0`, `merge_metadata()` ignored it because `spdx_id` had already been populated. Conversely, `osi_approved` was null in Chunk 1 and true in Chunk 6, which is why it was accepted.
4. `merge_metadata()` previously performed naive space-concatenation on summaries (`merged[key] = f"{merged[key]} {value}"`), accumulating multi-chunk summaries into a repetitive block.

**Resolution & Merge Fix (Commit `1e44ce5`):**
- **Strict SPDX Evidence Precedence:**
  1. `exact_spdx_id` supplied by a trusted caller is authoritative. (`exact_spdx_id` is an optional merge-function interface parameter on `merge_metadata()` / `extract_metadata_from_chunks()` and is not currently supplied or wired into the production extraction runner in `scripts/extract_metadata.py`).
  2. Otherwise, accept an SPDX identifier only when explicitly corroborated by the corresponding source chunk text using identifier-aware boundary matching (`(?<![a-zA-Z0-9.+-])ID(?![a-zA-Z0-9.+-])`).
  3. If multiple different identifiers are corroborated, return `null` rather than choosing arbitrarily.
  4. If candidates are not corroborated by source text, return `null`. Unanimous model agreement without source-text evidence is strictly rejected.
  5. If no identifier exists, return `null`.
- **Chunk Text Parity:** When `chunk_texts` is supplied, `len(chunk_texts) == len(results)` is strictly enforced, raising `ValueError` on length mismatch.
- **Trusted Override Validation:** `exact_spdx_id` normalizes whitespace and rejects blank or whitespace-only inputs with `ValueError`.
- **Summary Fix:** Naive concatenation was replaced with deterministic selection of the primary concise summary (the first non-empty summary from the ordered chunks).
- **Prompt Guidance:** Updated `prompts/extract_v1.md` to strictly prohibit guessing or constructing SPDX identifiers from licence names or document titles, mandating `null` when not explicitly stated.

#### Live production API verification (27 Nov 2026)

Read-only verification of the live deployed production API on Render yielded the following outcomes:
- `GET /v1/documents?doc_kind=licence&limit=3`: HTTP/API success, total 30.
- `GET /v1/documents?doc_kind=license&limit=3`: HTTP/API success, total 17.
- `GET /v1/usage`: 142 calls, 15 errors, 20 fallbacks, ₹8.660985 total application usage over seven days.
- **Usage scope:** The ₹8.660985 figure represents application-wide usage across all services and operations over seven days, not an extraction-only cost (the extraction-specific estimated cost is ₹8.345240 across 122 extraction calls).
- **Academic Free License v2.0 live status:** The live record for Academic Free License v2.0 (`f-0e482ccfd4cdbfe36b04`) in production still returns `spdx_id: AFPL-2.0` and a repeated summary. The fix in commit `1e44ce5` is committed in the PR branch `feat/day-09-prompts` but has not yet been deployed to Render.
- Input tokens: 219,409
- Output tokens: 97,916

### Milestone 4 — extraction implementation

- `DocMeta` forbids extra fields and validates strict Pydantic types. The extraction prompt describes all 12 model fields.
- Automated tests exercise JSON parsing, repair, validation, truncation recovery, configurable chunking, metadata merging, and persistence confirmation.
- Output truncation is detected via provider finish reason (`length`, `max_tokens`) or incomplete JSON at EOF, triggering targeted compact-retry messages before raising `LLMOutputTruncatedError`.
- Configurable settings precedence is enforced: CLI flags override environment-backed Settings, which override code defaults (`DEFAULT_EXTRACTION_CHUNK_CHARS = 4000`, `DEFAULT_EXTRACTION_MAX_OUTPUT_TOKENS = 1000`, `DEFAULT_EXTRACTION_RPM = 1.0`).
- The runner counts success only after the repository update is confirmed and committed. Existing parser metadata is merged, not replaced.

### Groq 400 and 413 investigation

- The original HTTP 400 response body and its structured fields are not present in project artifacts. The earlier error report preserved status but not provider details, so its cause remains unconfirmed.
- The original HTTP 413 response body and request identifier are also unavailable. A later read-only measurement of `f-b506cdbfb790bde64dd8` found five request bodies between 10,617 and 11,466 bytes for 8,000-character chunks (the final chunk had 7,225 characters). This does not prove that document was the original failed request.
- HTTP 400 and 413 responses now use the same sanitizer for `message`, `type`, `code`, and `param`. Request text, prompt text and keys are redacted. The request logger reports only serialized body size.
- No model parameter or default chunk size was changed based on the incomplete incident evidence.

### Milestone 5 — resumable extraction readiness

- The default runner target is 50 successfully persisted documents. `--max-attempts` caps distinct document attempts, including failed attempts. Completed documents are filtered by `doc_kind`; failures remain eligible and are prioritized on the next run.
- Safe failure IDs, reason codes, attempt counts and timestamps are stored locally in ignored `data/extraction_failures.json`. The state contains no document text or provider error body and requires reruns from the same workspace to preserve retry priority. No database schema change is required.
- Per-attempt progress, successful input/output token totals, estimated INR cost and final counts are reported. LLM provider attempts continue to be recorded through the existing `llm_calls` repository.
- The configured request-start rate is shared across Groq and Gemini, and applies to HTTP retries as well as first attempts.
- `scripts/verify_extraction_metadata.py` performs read-only verification and prints aggregate validation outcomes. It can check selected document IDs with repeated `--document-id` options.
- The following commands are retained as the reproducible operator procedure. They are examples, not a record of the exact commands used across the six batches that achieved the 50-record milestone.

```powershell
# Inspect a small pending sample (read-only).
uv run python scripts/check_pending_extraction.py

# After explicit approval, make at most five document attempts with Groq only.
uv run python scripts/extract_metadata.py --limit 5 --max-attempts 5 --rpm 2 --groq-only

# Verify the five IDs printed by the runner; repeat --document-id for each ID.
uv run python scripts/verify_extraction_metadata.py --document-id ID1 --document-id ID2 --document-id ID3 --document-id ID4 --document-id ID5
```

The five-attempt command may yield fewer than five successes if any attempt fails. Failed IDs remain pending and are retried first on a later run. Verify that each selected document has all DocMeta fields and that parser keys (`source`, `path`, `parser`, `pages`, `tables`, `chars`) remain present. The verifier reports only counts and validation outcomes, not metadata values.

For a manual SQL cross-check, replace the placeholders with the IDs printed by the runner:

```sql
SELECT
  external_id,
  metadata ?& ARRAY[
    'doc_kind', 'year', 'language', 'summary', 'topics', 'spdx_id', 'name',
    'osi_approved', 'copyleft_type', 'permissions', 'conditions', 'limitations'
  ] AS docmeta_fields_present,
  metadata ?& ARRAY['source', 'path', 'parser', 'pages', 'tables', 'chars']
    AS parser_metadata_present
FROM documents
WHERE external_id IN ('<ID-1>', '<ID-2>', '<ID-3>', '<ID-4>', '<ID-5>');
```

The full-corpus command, after provider availability and explicit run approval, is:

```powershell
uv run python scripts/extract_metadata.py --limit 50 --rpm 2 --groq-only
```

This targets 50 successful saves and stops earlier when no pending documents remain or the Groq-only circuit opens. `--max-attempts N` can cap the number of distinct documents attempted in a run.

### Day 9 runtime acceptance status

- **Runtime Target Complete:** Exactly 50 documents have been extracted, saved to Neon PostgreSQL, and independently verified using read-only transactions across Batches 1 through 6.
- All 50 records possess 100% of the 12 required DocMeta fields and all 6 original ingestion metadata fields.
- 788 documents remain without DocMeta in the database.

### Local Day 9 validation

- `uv run pytest tests/unit`: **214 passed** (including all SPDX boundary, length parity, override validation, and non-concatenation regression tests).
- `uv run ruff check .`: passed with 0 errors.
- `uv run ruff format --check .`: passed with 87 files clean.
- `git diff --check`: passed with 0 whitespace or merge conflicts.

---

## Day 10 — Background Ingestion Queue & Worker Notes

### D10 · Queue and worker
- First run: 20 documents queued, finished in 384 s. Done 10, skipped 0, failed 10
- Pace: 1.0 s per document (INGEST_RPM = 60, INGEST_CONCURRENCY = 2)

### Kill test
- Queued: 20. At the kill: queued 0, running 1, done 10, failed 9
- After the new worker: done 10 + skipped 0 + failed 10 = 20 (must be 20)
- Documents in the database: 818, different ids: 818 (must be equal)
- The interrupted items came back after 35 s. Why that long: Circuit breaker recovery timeout (30s) plus backoff schedule before half-open probe acquisition.
- Why nothing was doubled (one sentence, in my own words): Redis job deduplication via `_job_id="ingest:{id}"` combined with PostgreSQL document unique constraints and idempotent status transitions ensures an item is only processed once.

### Dead-letter list
| Stage (parse / extract / download / gave up) | Items | What I did |
|---|---|---|
| gave up after 3 tries | 18 | Preserved error details in PostgreSQL, marked failed after max_tries, and cleaned up Redis keys |
| gave up | 2 | Preserved root cause error message and kept records in dead-letter list without re-queueing |

### Live ingestion
- LicenseLens on Render: (Pending live verification in Milestone 7)
- A request without the token gets status 401 Unauthorized (detail: "invalid token")

### Week 2 against Monday's estimate
- docs/CAPACITY.md said: 7,376 pages, 5,532,340 tokens. docs/INGEST_REPORT.md says: 7,808 pages, 5,172,206 tokens
- The difference, and why: The actual corpus had +5.8% more pages (7,808 vs 7,376) but -6.5% fewer text tokens (5,172,206 vs 5,532,340), because several short legal disclaimers and single-paragraph licenses averaged fewer characters per page than the 750 token/page estimate.

### One thing that went wrong today, and how I fixed it
When the worker process was terminated mid-batch, items left in `running` status remained stuck indefinitely because ARQ's `run_job` drops failed jobs exceeding `max_tries` in Redis before user-level exception handlers can record the failure in PostgreSQL. I fixed this by implementing `recover_crashed_items()` in `IngestRepository` using PostgreSQL row-locking (`FOR UPDATE SKIP LOCKED`) during worker startup to reconcile orphaned jobs, mark items reaching max retries as failed, and safely re-queue items with attempts remaining.

### Three Key Learnings from Day 10
1. **Decoupling ingestion from HTTP cycles**: Transitioning from synchronous extraction to an asynchronous job queue (ARQ + Redis) allows the API to respond immediately (`202 Accepted`) while background workers handle rate limiting, timeouts, and LLM latency without dropping client connections.
2. **Crash recovery must be state-aware**: A job queue restart loses in-flight execution state. True resilience requires reconciling the database source of truth (PostgreSQL) against Redis state on startup, distinguishing between genuinely active workers and abandoned jobs using `arq:in-progress:` keys.
3. **Concurrency safety requires multi-layer coordination**: Preventing duplicate execution across distributed workers requires row-level locking (`FOR UPDATE SKIP LOCKED`) in PostgreSQL to avoid race conditions during recovery, alongside Redis atomic transaction checks (`WATCH`/`MULTI`) during enqueuing.

### Live Crash-Recovery Verification (28 Nov 2026)
- **Execution Command**: `uv run arq licenselens.workers.main.WorkerSettings --burst`
- **Item 46 Recovery**:
  - Previous status: `running`
  - Attempts: `3` (reached `max_tries = 3`)
  - New status: `failed`
  - Previous error preserved: `gave up: started 3 times and never finished; last error: try 2 failed: CircuitOpenError: gemini circuit is open`
- **Final Job Counts (Job `390d5b35446a4789b00c39560ac2535f`)**:
  - Done: 10
  - Failed: 10
  - Running: 0
  - Queued: 0
  - Total: 20
- **Deduplication & Item Integrity**: No new ingestion job was created, no completed items were reprocessed, and no items were re-enqueued into Redis.
- **Verification Note**: Crash recovery was verified live against PostgreSQL. 10 of the 20 items failed due to processing and upstream LLM provider errors (rate limits, 503 service unavailable, timeouts, and circuit-breaker openings); crash recovery correctly resolved the interrupted state without falsely claiming all 20 succeeded.

## Answer key

Mapping the 10 real user questions from [docs/QUESTIONS.md](docs/QUESTIONS.md) to candidate corpus documents and pages for Week 3 retrieval evaluation:

| # | Question | Document title | Page number | Note / Citation |
|---|---|---|---|---|
| 1 | What are the conditions of the Apache-2.0 licence? | `_licenses/apache-2.0.txt` | Page 3 | Section 4: conditions for reproduction and distribution (give notice, retain notices, include NOTICE file) |
| 2 | What is the difference between GPL-2.0-only and GPL-2.0-or-later? | `GPL-2.0-only` / `GPL-2.0-or-later` | Page 13 | "How to Apply These Terms": specifying version 2 only vs. "either version 2 or (at your option) any later version" |
| 3 | What does the AGPL require for software used over a network? | `_licenses/agpl-3.0.txt` | Page 11 | Section 13: Remote Network Interaction requires offering corresponding source code to network users |
| 4 | Our closed-source SaaS uses packages under MIT, BSD-3-Clause, LGPL-2.1, MPL-2.0 and one AGPL-3.0 library. Which are fine, which add obligations, and which is a blocker? | `_licenses/agpl-3.0.txt` | Page 11 | AGPL-3.0 Section 13 is a network-copyleft blocker for closed SaaS; MIT/BSD are permissive; LGPL/MPL require isolation |
| 5 | Compare MIT and Apache-2.0 for a startup's own open-source SDK. | `_licenses/mit.txt` / `_licenses/apache-2.0.txt` | Page 1 / Page 3 | MIT is short permissive; Apache-2.0 adds explicit patent grant (Sec. 3) and trademark restrictions (Sec. 6) |
| 6 | Will our investor accept our licence report? | not in my corpus | - | Unanswerable business question; outside open-source legal text corpus (must refuse: "I don't know") |
| 7 | Can I use an MIT-licensed library in my closed-source commercial application? | `_licenses/mit.txt` | Page 1 | Grants unrestricted permission to "use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies" |
| 8 | What copyright and licence notices must we preserve when using Apache-2.0 dependencies? | `_licenses/apache-2.0.txt` | Page 3 | Section 4(a)-(d): retain copyright, patent, trademark notices, license copy, modification notices, NOTICE file |
| 9 | If a dependency offers MIT OR Apache-2.0, can we choose either licence? | `_licenses/apache-2.0.txt` / `_licenses/mit.txt` | Page 1 / Page 1 | Dual licensing allows licensee to select either set of terms based on compatibility requirements |
| 10 | What should we check before distributing software that contains LGPL-licensed libraries? | `_licenses/lgpl-3.0.txt` | Page 2 | Section 4: Combined Works conveying terms (relinking mechanism, source code for library or interface) |

## D11 · Chunking: two strategies

<!-- chunks:start -->
| | fixed | structure |
|---|---|---|
| Documents | 818 | 819 |
| Chunks | 15,523 | 17,327 |
| Parents (bigger context) | 0 | 4,985 |
| Tokens in all chunks | 6,028,296 | 5,163,702 |
| Smallest | 54 | 9 |
| 10% are below | 389 | 137 |
| Median | 398 | 333 |
| 90% are below | 399 | 397 |
| Largest | 400 | 744 |
| Tiny (under 20 tokens) | 0 | 2 |
| Over the limit | 0 | 317 |
| Exact duplicates | 874 | 1,287 |
| Document with most chunks | APL-1.0 (0%) | APL-1.0 (0%) |
| of kind `list` | 0 | 35 |
| of kind `text` | 15,523 | 17,292 |

Chunk limit: 400 tokens. Histogram (tokens: chunks):

```
fixed
       0-49                                0
      50-99                                102
    100-199                                218
    200-299 #                              256
    300-399 ############################## 14946
    400-599                                1
    600-999                                0
      1000+                                0
structure
       0-49 #                              207
      50-99 ##                             817
    100-199 ######                         2143
    200-299 ###########                    3686
    300-399 ############################## 10109
    400-599 #                              361
    600-999                                4
      1000+                                0
```
<!-- chunks:end -->

### D11 · My decision

Spot checks (5 per strategy, seed 11). For each: could it answer a question on its own?

| # | Strategy | Document, page | Tokens | Makes sense alone? | Problem |
|---|---|---|---:|---|---|
| 1 | structure | CUA-OPL-1.0, page 36 | 390 | Partly | No heading; starts mid-content |
| 2 | structure | RPL-1.5, page 24 | 226 | Partly | No heading; contains licence metadata |
| 3 | structure | RPL-1.5, page 32 | 392 | Partly | No heading; starts mid-content |
| 4 | structure | SHL-0.5, page 6 | 375 | Partly | No heading; starts mid-definition |
| 5 | structure | ZPL-1.1, page 3 | 385 | Partly | No heading; ends with incomplete metadata |
| 6 | fixed | GFDL-1.3-no-invariants-or-later, page 4 | 399 | Partly | Starts mid-content; text cut at boundary |
| 7 | fixed | LGPL-2.0-only, page 4 | 398 | Mostly | Clause 4 complete; clause 5 begins at boundary |
| 8 | fixed | SPL-1.0, page 12 | 399 | Mostly | Legal terms; no heading |
| 9 | fixed | SSPL-1.0, page 35 | 396 | Yes | Section 14 is coherent |
| 10 | fixed | _licenses/epl-1.0.txt, page 4 | 398 | Partly | Ends with incomplete phrase |

- The chunk that holds the answer to my question 1 ("What are the conditions of the Apache-2.0 licence?"): structure chunk 21544 (page 3), fixed chunks 37335 and 37336. I would rather show the model the structure chunk because all four conditions are together.
- I chose the structure strategy because the Apache-2.0 answer is together in one 354-token chunk, while fixed splits it across two chunks.
- Chunk size: 400 tokens, because it provides enough context while keeping chunks manageable.

### One thing that went wrong today, and how I fixed it

The random spot checks did not include the Apache-2.0 document. I inspected the ChunkRepository sampling query and used a direct database query to locate the Apache-2.0 chunks for both strategies.

## D12 · Embeddings and vector cache

### Embedding cache design and cache-hit behavior
- **Schema (`embedding_cache`)**: Defined in `src/licenselens/db/models.py` (`EmbeddingCache`) and migration `migrations/versions/6b87474a9dd4_add_embedding_cache.py` with composite primary key `(sha256, model, dims)` and `vector` (`ARRAY(REAL)`).
- **Content-addressed deduplication**: Only non-parent chunks (`Chunk.kind != "parent"`) are embedded, grouped by `Chunk.sha256`. Across the 17,327 `structure` chunks (which include 1,287 exact-duplicate text hashes), this reduces the corpus to **16,040** unique texts to embed.
- **Model/dimension isolation**: Because `(model, dims)` are part of the primary key, vectors from different embedding models or Matryoshka truncation sizes (e.g., 768 vs. 256) never collide or mix.
- **Cache-hit & crash-resume behavior**:
  - `missing()` selects distinct `(sha256, text)` pairs not yet in `embedding_cache` for the active `(model, dims)`.
  - `embed_chunks()` paces requests with `TokenPace(embed_tpm)` and commits each batch (`embed_batch = 16`) immediately using `INSERT ... ON CONFLICT DO NOTHING`.
  - Re-running `scripts/embed_corpus.py` or re-ingesting an already-cached document skips all cached hashes (`embedded = 0`) with zero API requests.
- **Worker integration**:
  - `src/licenselens/workers/main.py` initializes `ctx["embedder"] = build_embedder(settings)` (`EMBED_API_KEY` or `GEMINI_API_KEY`) and `ctx["embed_pace"] = TokenPace(settings.embed_tpm)` on startup.
  - `src/licenselens/workers/ingest.py` (`process()` Step 4) calls `embed_chunks(..., document_id=document.id)` after chunking and metadata refresh. Non-retryable client errors (`400`, `401`, `403`, `404`) raise `Permanent`, while `429`, `5xx`, and network errors propagate for ARQ queue retry.

### Corpus embedding progress
- **Gemini embedding model (`gemini-embedding-001` @ `768` dims, `structure` strategy)**: **16,040 / 16,040** unique chunk vectors cached in `embedding_cache`.
- **Local BGE model (`local:BAAI/bge-small-en-v1.5` @ `384` dims, `structure` strategy)**: **16,040 / 16,040** unique chunk vectors cached in `embedding_cache`.
- **Remaining**: **0** corpus chunk embeddings remaining.
- **Status**: Both embedding runs completed successfully; incremental batch commits (`embed_batch = 16` / `256`) resumed cleanly from earlier cached batches without re-embedding existing hashes.

### Model comparison status
- **Complete**: Both `gemini-embedding-001 @ 768` and `local:BAAI/bge-small-en-v1.5 @ 384` have all **16,040 / 16,040** unique chunk vectors cached in `embedding_cache`, and the corrected 10-question evaluation comparison (`scripts/compare_embeddings.py` against `eval/retrieval_set.jsonl`) is complete.
- **Selected candidate**: `gemini-embedding-001 @ 768` (primary candidate); `BAAI/bge-small-en-v1.5 @ 384` (local lower-storage, lower-latency alternative).
- **Readiness**: Day 12 retrieval accuracy (`44%` Hit@5 for `gemini-embedding-001 @ 768`, `22%` Hit@5 for `BAAI/bge-small-en-v1.5 @ 384`) is not yet production-ready.

## D12 · Embedding models compared

<!-- embeddings:start -->
| Model @ size | Hit@5 | MRR | Vectors | MB | ms per question | Best score: answerable (median) | unanswerable (max) |
|---|---|---|---|---|---|---|---|
| gemini-embedding-001 @ 768 | 44% | 0.46 | 17,327 | 53.2 | 268 | 0.75 | 0.63 |
| local:BAAI/bge-small-en-v1.5 @ 384 | 22% | 0.20 | 17,327 | 26.6 | 142 | 0.76 | 0.75 |

Rank of the first right chunk for every question (- = not in the top 20):

| # | Question | gemini-embedding-001 @ 768 | local:BAAI/bge-small-en-v1.5 @ 384 |
|---|---|---|---|
| 1 | What are the conditions of the Apache-2.0 licence? | - | - |
| 2 | What is the difference between GPL-2.0-only and GPL-2.0-or-later? | 1 | 2 |
| 3 | What does the AGPL require for software used over a network? | - | - |
| 4 | Our closed-source SaaS uses packages under MIT, BSD-3-Clause, LGPL-2.1 | - | - |
| 5 | Compare MIT and Apache-2.0 for a startup's own open-source SDK. | 1 | 13 |
| 6 | Can I use an MIT-licensed library in my closed-source commercial appli | 1 | - |
| 7 | What copyright and licence notices must we preserve when using Apache- | 1 | 1 |
| 8 | If a dependency offers MIT OR Apache-2.0, can we choose either licence | 11 | 16 |
| 9 | What should we check before distributing software that contains LGPL-l | - | 6 |
<!-- embeddings:end -->

### D12 · My decision

After completing all 16,040 corpus vectors for both models and re-running the comparison against the source-verified `eval/retrieval_set.jsonl` labels:

- **Primary candidate:** Select **`gemini-embedding-001 @ 768`** as the primary retrieval embedding candidate.
- **Lower-footprint alternative:** Keep **`local:BAAI/bge-small-en-v1.5 @ 384`** as the lower-storage, lower-latency local CPU alternative when offline execution or zero API quota dependency is needed.
- **Effect of corrected evaluation labels:** Fixing the off-by-one `GPL-2.0` page expectation (`p.13` -> `p.14`) and adding source-verified `spdx-licences/*.json` and `_licenses/*.txt` locations improved measured performance for both models:
  - `gemini-embedding-001 @ 768`: **11% Hit@5 / 0.13 MRR** -> **44% Hit@5 / 0.46 MRR**
  - `local:BAAI/bge-small-en-v1.5 @ 384`: **0% Hit@5 / 0.01 MRR** -> **22% Hit@5 / 0.20 MRR**
- **Metric trade-offs (17,327 structure chunks, 16,040 unique texts):**
  - **Retrieval quality:** `gemini-embedding-001 @ 768` delivers **2x higher Hit@5** (`44%` vs. `22%`) and **2.3x higher MRR** (`0.46` vs. `0.20`), placing 4 of 9 answerable questions at Rank #1 (Q2, Q5, Q6, Q7) compared to 2 in top 5 for BGE (Q7 at #1, Q2 at #2).
  - **Storage:** `local:BAAI/bge-small-en-v1.5 @ 384` uses half the vector storage (**26.6 MB** vs. **53.2 MB**).
  - **Query latency & quota:** `local:BAAI/bge-small-en-v1.5 @ 384` is faster per query (**142 ms** vs. **268 ms**, no network/API quota dependency), whereas `gemini-embedding-001 @ 768` incurs API latency and rate-limit exposure.
- **Score separation & threshold caveat:** On this run, `gemini-embedding-001 @ 768` showed a `0.12` gap between answerable median (`0.75`) and unanswerable max (`0.63`), compared to `0.01` for `local:BAAI/bge-small-en-v1.5 @ 384` (`0.76` vs. `0.75`). However, **no production similarity threshold can be claimed or calibrated from only 10 evaluation questions** (9 answerable, 1 unanswerable); a larger negative/boundary evaluation set is required before setting cutoff thresholds.
- **Readiness assessment:** **44% Hit@5 is not yet production-ready.** Dense retrieval alone still misses 5 of 9 answerable questions in top 5 (with Q1, Q3, Q4, and Q9 outside top 20 for Gemini) due to raw JSON/HTML boilerplate (`spdx-licences/*.json`), multi-language `i18n` files, and cross-license synthesis queries. Hybrid retrieval (pgvector + keyword search), metadata filtering, and corpus noise reduction in Days 13-15 are required next.



### D13 · Search

- Question 1: Apache-2.0 document at rank 1 (score 0.7902).
- Question 6: Unanswerable question top score: 0.6278.
- A filter I tried: ?doc_kind=guideline → 0 results.

### One thing that went wrong today, and how I fixed it

- Redis worker could not connect to Redis. FastAPI health and vector search still worked.

## D13 · The index: recall against speed

<!-- index:start -->
17,327 vectors, 50 queries, k = 10.

| Search | recall@10 | p95 ms | median ms |
|---|---|---|---|
| Exact (no index) | 100% | 128.5 | 118.3 |
| HNSW, ef_search = 10 | 99% | 59.1 | 50.9 |
| HNSW, ef_search = 40 | 99% | 54.1 | 50.0 |
| HNSW, ef_search = 100 | 99% | 65.4 | 51.8 |

EXPLAIN ANALYZE (ef_search = 10):

```
Limit  (cost=214.42..312.77 rows=10 width=12) (actual time=0.227..0.274 rows=10.00 loops=1)
  Buffers: shared hit=227
  ->  Index Scan using ix_chunks_embedding_hnsw on chunks  (cost=214.42..100234.12 rows=10170 width=12) (actual time=0.226..0.272 rows=10.00 loops=1)
        Order By: (embedding <=> '[-0.007884418,0.00107158,-0.009719472,-0.046239447,0.02416675,-0.0026632326,0.028391058,-0.020892303,0.062156264,-0.004962926,-0.02197694,-0.012780883,-0.02693046,-0.0072939936,0.24475838,0.051001593,0.038397804,0.032553524,0.06680438,0.00905448,0.005229311,-0.024271244,0.016724022,-0.019923255,0.03932771,-0.021047913,0.03378867,0.040886942,0.050959665,-0.007646527,-0.0171042,-0.002620265,0.01903881,0.007549252,0.0053262804,0.024287758,0.037903503,-0.0018700234,0.010327685,0.025178295,-0.013000046,0.0074949143,0.0032145164,-0.025104474,0.012049576,0.031105556,-0.009569975,0.005482604,0.011636854,0.019867241,-0.0007796772,-0.044810295,-0.031184442,-0.2911826,0.00031163308,-0.014958945,-0.0122237485,-0.035876922,0.023162117,-0.022058703,-0.0051237415,0.06640169,-0.014719762,-0.06127731,-0.014646061,-0.024155637,-0.007888919,-0.025770083,-0.046077296,0.004836934,-0.053195715,0.0040498404,0.017648768,-0.009246803,0.01608071,-0.038959224,-0.0034620187,-0.0029581513,0.010119429,0.0006864508,-0.04337045,-0.063509144,0.00899631,-0.046661213,0.0073743644,-0.014460575,-0.008994885,-0.017869864,-0.028019654,0.00878124,-0.00030539537,-0.010697095,0.0064503616,0.002990299,-0.034065146,0.008560365,0.0052533587,0.023164336,-0.004986255,-0.034331594,-0.014418618,-0.0055329097,0.031414043,-0.00019513033,-0.0043487735,-0.011043542,0.009539818,-0.015023937,0.0176168,0.028579932,0.0093361335,-0.018704817,-0.050539616,-0.0009834855,0.016476613,-0.23583914,-0.0242002,0.036107782,-0.033526614,-0.0031715562,0.054514505,-0.029723,0.033508893,0.028611274,0.012223279,-0.0006775791,0.038784157,-0.021923179,-0.01726166,-0.019551285,0.016935121,-0.0368927,0.004685995,0.016703544,-0.0704474,0.010464678,-0.020827156,-0.006147028,-0.031348795,-0.018784745,0.04697042,0.0072312197,0.019250669,0.014793782,0.018254628,0.009640137,0.013014894,-0.0028744724,-0.011115507,-0.0052996823,0.009253339,0.011695885,-0.015481276,-0.0031260955,0.029010195,-0.044502214,-0.02993595,0.018892812,0.01036951,0.021901466,-0.02176595,-0.012759812,-0.022486627,0.024200292,-0.036903743,0.02537214,-0.019013181,-0.02064516,-0.0422836,0.030526545,-0.021440113,-0.04107683,0.05642455,-0.009116325,0.010328259,0.037310798,0.017333698,0.037641708,-0.0040563834,-0.048081532,-0.023799352,-0.010747382,0.025394928,0.002077521,-0.021540608,0.0047758827,-0.026739832,-0.051453315,0.005205581,0.03608134,0.020799845,-0.025121247,0.02468066,-0.0613308,0.012901154,-0.06574451,-0.008195815,0.004531431,0.024696872,-0.0020697208,0.020655151,0.032804556,0.0051980955,0.002125384,-0.008657237,0.036915824,-0.0016484834,-0.031244865,0.062206976,-0.014641683,0.029887712,0.0039599426,-0.001912463,0.016599732,-0.017790604,-0.02681352,-0.006352371,-0.06030644,-0.009788923,-0.008175932,0.02780517,-0.003910382,0.011533259,-0.0076798955,-0.023672407,-0.03537046,0.018400833,-0.012193247,0.015258523,-0.022176584,0.03457773,0.057098933,0.015934847,0.004937007,0.02383388,-0.003954572,0.04091639,0.00088287005,0.009497427,0.033545423,0.021181835,0.021520624,0.03615233,0.009033156,0.005407786,-0.009073558,-0.023938164,-0.01896407,-0.026323395,0.0018660023,-0.029960867,0.022881623,0.02475181,0.0075807865,-0.03898507,-0.0169631,-0.026241511,-0.003563328,-0.038404923,-0.035532173,-0.010907273,-0.039128378,0.03707703,-0.042846136,0.033860426,0.005365787,-0.003155518,0.0008592735,-0.027104307,0.043019116,-0.0259822,-0.017747385,0.01890374,0.002936832,0.047675062,-0.0024745134,-0.11312064,0.050329253,-0.04825786,-0.005221823,0.024356289,0.014038776,-0.020886026,-0.021703016,-0.042160194,0.0032911387,-0.049101543,-0.0037287716,0.061143618,-0.051311664,0.012132934,-0.016887775,-0.007249307,0.010837225,0.011191979,-0.02510805,-0.009718302,-0.00758268,-0.030462436,-0.05938341,0.0061436626,-0.012698029,0.047611207,0.07002066,-0.00080600556,0.015746586,-0.015235168,0.079318486,-0.025485743,0.015419806,-0.0071807653,0.06101442,0.013988799,-0.01498174,-0.020971794,-0.030177344,0.024870414,0.01684144,0.028466014,-0.005026885,-0.008059292,-0.014735078,-0.027395867,-0.02750529,-0.041236386,-0.0052050995,0.036520403,-0.06561722,0.058521695,0.021649608,0.006510031,0.021966165,0.049758896,0.034036387,-0.015025913,0.05217416,0.011084412,-0.009775133,-0.01724392,0.023114787,0.010220151,0.035478514,-0.034836493,-0.01902118,0.001568322,-0.010417299,-0.04936973,0.029563766,-0.028179476,-0.013360801,0.033375803,-0.008021668,0.043362115,-0.015303104,0.010898991,0.041951798,-0.003725567,0.008220223,0.00061773043,0.06743998,0.016267173,-0.07056327,0.011620844,0.017953862,0.023651479,-0.030724876,0.007992216,0.0057204165,-0.013019619,-0.002143623,-0.0481941,0.016175907,-0.015094995,0.054320585,-0.0017249583,0.023261039,-0.02019617,0.026242504,-0.0052649933,0.03309655,-0.0069254925,0.012503405,-0.018845968,-0.017497769,-0.031371508,-0.004777812,0.006113394,-0.015646229,-0.04289402,0.0011330805,0.025037004,0.04512745,-0.054661866,0.00019219557,-0.02173543,-0.008317301,-0.024960557,-0.0322663,0.024443934,-0.02584465,0.041392054,0.03618084,-0.025286127,0.036216144,-0.028322501,-0.04345094,-0.03992849,-0.020913323,-0.009757525,-0.01726193,-0.0117501635,-0.020832257,0.06755499,0.02461874,0.022712747,0.012224509,-0.0472796,0.027058968,0.014322568,0.037040085,-0.011141068,0.016730316,-0.0027181853,0.016576488,0.062150437,-0.01137792,-0.0019378489,-0.014882637,-0.01857216,-0.021506337,0.01709457,-0.0086255595,0.019983143,-0.110709816,-0.028120512,-0.050147742,-0.04486034,0.0059423926,-0.009481884,-0.0040014507,0.046918638,-0.021641169,-0.0010300395,-0.058180086,0.012592202,0.018683204,-0.004472695,0.0053061577,-0.055322815,-0.02051809,0.041958563,0.020242011,-0.002881201,-0.046993565,0.024405248,0.058613304,-0.048295833,0.027662631,0.030171894,0.058354046,0.004734779,-0.037634004,0.021052178,-0.023007816,-0.024324542,-0.023535987,-0.038187906,-0.005579697,-0.010106966,0.0392083,0.010495583,0.00012563878,0.017666688,-0.018187793,-0.012056256,0.013351865,0.0051899296,0.0071793445,0.014169047,0.006789893,0.032516513,-0.044224296,0.0011507837,0.0006353477,-0.019318936,0.0150185665,-0.01218693,-0.015219436,-0.005307807,0.0055452264,-0.0035854196,0.050556045,-0.0061481297,-0.027576491,-0.0800401,-0.026929073,-0.02912097,0.031860463,0.022198493,0.008137992,0.058022525,-0.034626674,0.004926775,0.0126511045,-0.03867809,-0.03123609,0.020834148,-0.00452608,-0.053493943,0.00847811,-0.081077985,-0.0073558786,-0.006634443,-0.008570542,-0.015767422,0.019657092,-0.006667038,0.011547358,-0.021106586,0.0013837292,0.029490625,3.8382124e-05,-0.03475636,0.046093106,-0.017613126,-0.022441236,0.02924938,-0.00089518144,0.028460547,0.027531797,-0.045653783,0.07560532,-0.012529655,-0.0094642155,0.012193277,-0.049839105,-0.005718774,-0.0060210684,0.024439598,0.033529017,-0.023702947,-0.0044643898,0.021965148,-0.03970083,0.0004361499,-0.20348184,-0.012949068,0.023417698,0.031223804,-0.0019077299,-0.03787326,0.0393689,-0.015972063,0.008948184,0.02534829,0.042070072,0.000921504,-0.010565899,0.027701905,0.020628395,0.019048188,-0.018049043,0.01016729,0.0435869,-0.025179349,0.0003759074,0.0032164564,-0.0046870806,-0.026867736,-0.06252175,-0.06668191,-0.0027609796,0.02317878,-0.0020501497,-0.0038534312,-0.0041011455,-0.00393092,-0.0004375009,0.017138395,-0.007687503,-0.011045295,-0.0052107912,-0.0075519206,-0.018346578,0.016914448,-0.054175142,-0.05918879,0.024423674,0.016310783,0.013269806,0.057956554,0.03200814,-0.0204203,0.028608792,0.011684834,-0.0880697,-0.00079752185,-0.012472224,-0.019873125,-0.0614264,-0.00028186018,-0.01577957,-0.04123824,-0.020572986,-0.007551013,-0.050672807,0.021540273,-0.017091712,0.032854993,-0.022211,-0.025757533,-0.03066928,0.030851144,-0.0070555746,0.023411984,-0.016324425,-0.011566175,-0.0018490133,0.018389238,-0.026248407,-0.028774967,0.03164401,0.022158941,0.013746643,0.045353204,-0.014953525,-0.0065194685,-0.15930732,0.00083453977,-0.011587923,0.012879345,-0.010927009,0.0036212436,0.02311692,-0.016321301,0.026182715,-0.047757704,0.016640252,-0.041063562,0.015283376,-0.049978305,0.040574018,-0.03758271,0.044436455,-0.0058904896,-0.032311596,-0.009014131,-0.047642156,0.01688435,0.016791062,-0.027540745,-0.014125519,0.038286902,0.00906526,0.015952539,-5.3726442e-05,-0.039863963,0.010245872,-0.24497986,0.038998652,-0.010186122,-0.019754108,0.015121521,-0.011002494,0.020843158,-0.030868318,0.039911136,-0.0105882725,-0.02053632,-0.040102594,-0.04530587,0.008374983,0.02281713,0.21577534,0.017974226,-0.013336112,4.6435467e-05,-0.04712815,0.021090291,-0.079165176,-0.02496798,0.016482497,0.010724637,-0.0046237027,0.006475288,-0.026676536,-0.042392522,-0.037563685,0.038544305,0.012196753,-0.0144532425,-0.010469255,0.008093701,-0.016638428,-0.0143948,-0.0056156972,0.013881175,-0.013180636,-0.026758755,0.035901062,-0.021232957,0.023240302,0.02378533,-0.009346613,-0.031122042,-0.036059752,-0.00040235565,-0.0055049662,-0.028061245,-0.08984071,0.028614268,0.026866976,0.036771614,0.010452173,0.008912189,0.012523563,0.044777293,0.02321814,0.041223913,0.0073830173,-0.013966571,0.015889212,0.0025218034,-0.004111469,-0.0041872407,0.0036640547,0.028358465,-0.025012136,0.019978194,0.00037684842,0.010995731,0.025568625,-0.012495101,0.005993743,-0.03563475,0.009583894,0.024620745,-0.0038594382,-0.023053175,-0.01045957,0.013471771,-0.03265535,0.02393737,-0.003089872,-0.029178366,-0.0070279646,0.0058650263,-0.0015260151,0.0039414437,0.02301881,-0.094534576,-0.018045807,0.005216774,0.019166032,-0.031896446,0.06413064,-0.06087206,0.022838956,0.002404374,0.020542901,0.053009357,-0.0026703854,-0.028042113,0.039112084,-0.00020991676,-0.0422499,-0.0087569365,0.006786934]'::vector)
        Filter: ((embedding IS NOT NULL) AND ((strategy)::text = 'structure'::text))
        Index Searches: 1
        Buffers: shared hit=227
Planning:
  Buffers: shared hit=1
Planning Time: 0.095 ms
Execution Time: 0.313 ms
```
<!-- index:end -->

### D13 · Production search latency

- Endpoint: GET /v1/search
- Query: Apache-2.0 licence conditions
- Requests: 5
- Results returned: 5 per request
- Latencies (ms): 601.33, 93.25, 86.39, 91.73, 81.99
- Median latency: 91.73 ms
- Observed maximum (5 samples): 601.33 ms
- First request was substantially slower than subsequent requests.

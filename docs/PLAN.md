# Tango API Integration Plan: Local Files, Optional S3

December 7, 2026. Exported from the plan document; the code in this repository implements it.

## Goals and scope

A Python command-line tool built on the official `tango-python` SDK copies every read-only Tango dataset to a
local folder by default, or to S3 when configured: one full backfill, then scheduled incremental refreshes.
That is roughly 45 datasets across awards, assistance, entities, opportunities, legal, budget and reference
data.

- **Runs on:** any workstation or server with Python 3.12 and a Tango API key. No AWS account, containers or
  scheduler are needed for the default setup.
- **In scope:** every GET list and detail endpoint that returns records, plus child endpoints whose rows no
  parent collection already returns.
- **Out of scope:** webhooks (alerts, endpoints, event types, sample payloads) and every POST, PATCH or DELETE
  call, including `/api/validate/`.
- **Off by default, can be switched on:** query utilities that return computed answers rather than records
  (resolve, attachment search, NAICS, PSC and entity metrics), and the deprecated agencies, departments and
  offices endpoints, which organizations replaces.
- **Outputs:** gzipped JSON Lines exactly as the API returned them, plus a manifest per run, written under one
  output root. The root is a local folder by default (`./tango-data`) or an S3 prefix when `TANGO_OUTPUT`
  points at one; the layout is identical. Curated tables (Parquet or Iceberg) are a later, optional step.

The integration is done when:

1. Every in-scope dataset lands in the output root with a manifest and a row count that reconciles to the
   API's `count`.
2. A failed or rate-limited run resumes from its last page without duplicates.
3. Scheduled refreshes finish inside the plan's daily request quota.

## How the Tango API behaves

The request quota, not code, sets the pace of this project: every page costs one request and returns at most
100 rows. The facts below drive the design choices in later sections.

| Topic | What Tango does | Design consequence |
| --- | --- | --- |
| Base URL | Docs call `https://tango.dev/api/`; the SDK defaults to `base_url="https://tango.makegov.com"` | Pin the base URL in config; confirm with MakeGov |
| Auth | API key in the `X-API-KEY` header; OAuth2 client credentials also supported | Key in the `TANGO_API_KEY` environment variable, which the SDK reads by default; never in code |
| Python SDK | `tango-python` 1.21.0 (2026-10-29), Python 3.12+, `TangoClient`, dict-style results | Pin the version; build on 3.12 |
| Paging | `page` + `limit` on most endpoints; keyset `cursor` on contracts, IDVs, OTAs, OTIDVs and IDV children; `limit` max 100 | One walker follows the API's next link (page or cursor), `limit=100` |
| Counts | On large endpoints, filtered counts are exact up to 10,000, then estimates; `X-Results-CountType` says which; `exact=true` forces a full count | Reconcile with `exact=true` once per partition |
| Response shape | SDK defaults are minimal (e.g. `CONTRACTS_MINIMAL`); `shape=` picks fields and expansions such as `recipient(*)` | A full shape per dataset |
| Rate limits | Daily and per-minute windows per account, shared by all keys and tokens; 429 body carries `wait_in_seconds` | One global limiter; stop cleanly when the daily window is spent |
| Retries | The SDK sends one request per call and never retries; `TangoRateLimitError` exposes `wait_in_seconds` and `limit_type` | Our own retry wrapper around every call |
| Tier gates | A blocked request returns 403 `tier_required` | Log, skip the dataset, keep the run going |
| Change tracking | Contracts have no last-modified field; `award_date` and `fiscal_year` are the only top-level dates | Rolling re-pull windows plus a periodic full refresh |

The plan tier decides how fast the backfill runs:

| Plan | Requests/day | Burst/min | Ceiling at 100 rows/request |
| --- | --- | --- | --- |
| Free | 100 | 25 | 10,000 rows/day |
| Small | 1,500 | 100 | 150,000 rows/day |
| Medium | 7,500 | 100 | 750,000 rows/day |
| Large | 25,000 | 100 | 2.5 million rows/day |
| Enterprise | 150,000+ (negotiated) | 500+ | 15 million+ rows/day |

At 100 calls a minute, the Large plan's 25,000 daily requests take about 4 hours 10 minutes, so one nightly
window spends the whole quota. MakeGov's Foundation plan instead delivers the corpus as bulk files, refreshed
quarterly or monthly, and is the cheaper route for the historical award backfill.

Sources: [authentication](https://docs.makegov.com/getting-started/authentication/),
[rate limits](https://docs.makegov.com/guides/patterns/rate-limits/),
[result counts](https://docs.makegov.com/guides/patterns/result-counts/),
[SDK pagination](https://docs.makegov.com/sdks/python/pagination/),
[SDK shapes](https://docs.makegov.com/sdks/python/shapes/),
[SDK changelog](https://docs.makegov.com/sdks/python/changelog/),
[contracts dictionary](https://docs.makegov.com/data-dictionary/contracts/),
[pricing](https://tango.dev/subscriptions/pricing/).

## Endpoint inventory

Every path, key and date filter below was confirmed from the `tango-python` 1.21.0 source;
`config/endpoints.yaml` is the working copy. All calls go through the SDK's client. The four assistance award
endpoints, subgrants and award announcements have no SDK method yet, so their shapes come from the data
dictionary.

| Domain | Endpoint | SDK method | Paging | Key | Load pattern |
| --- | --- | --- | --- | --- | --- |
| Reference | `/api/organizations/` | `list_organizations` | page | `fh_key` | Snapshot weekly, `include_inactive=true` |
| Reference | `/api/naics/`, `/api/psc/`, `/api/business_types/`, `/api/mas_sins/`, `/api/assistance_listings/` | `list_naics`, `list_psc`, `list_business_types`, `list_mas_sins`, `list_assistance_listings` | page | `code`, `code`, `code`, `sin`, `number` | Snapshot weekly |
| Legal | `/api/protests/` | `list_protests` | page | `case_id` | Daily incremental on `filed_date_after` and `decision_date_after`; monthly snapshot |
| Legal | `/api/contract_appeals/` | `list_contract_appeals` | page | `uuid` | Daily incremental on `decision_date_after`; monthly snapshot |
| Legal | `/api/federal_register/` | `list_federal_register_documents` | page | `uuid` | Backfill by month from 1994; daily incremental on `publication_date_after`; weekly refresh |
| Opportunities | `/api/opportunities/` | `list_opportunities` | page | `opportunity_id` | Daily incremental on `last_notice_date_after`; monthly snapshot |
| Opportunities | `/api/notices/` | `list_notices` | page | `notice_id` | Backfill by month; daily incremental on `posted_date_after`; weekly refresh |
| Opportunities | `/api/forecasts/` | `list_forecasts` | page | `id` | Daily incremental on `modified_after`; monthly snapshot |
| Opportunities | `/api/grants/` (Grants.gov) | `list_grants` | page | `grant_id` | Daily incremental on `posted_date_after`; weekly snapshot for status changes |
| Opportunities | `/api/sbir/topics/`, `/api/sbir/solicitations/` | `list_sbir_topics`, `list_sbir_solicitations` | page | `topic_id`, `solicitation_id` | Snapshot weekly |
| Opportunities | `/api/dibbs/rfqs/`, `/rfps/`, `/awards/` | `list_dibbs_rfqs`, `list_dibbs_rfps`, `list_dibbs_awards` | page | `uuid` | Backfill by month; daily incremental on issue, issued or posted date; weekly refresh |
| Opportunities | `/api/sled/opportunities/`, `/api/sled/forecasts/` (beta) | `list_sled_opportunities`, `list_sled_forecasts` | page | `opportunity_id`, `forecast_id` | Daily incremental on `modified_after`; monthly snapshot |
| Opportunities | `/api/sled/opportunities/{id}/revisions/` | `list_sled_opportunity_revisions` | fan-out | none | Daily, only for opportunities in the parent's latest run |
| Opportunities | `/api/sled/opportunities/coverage/` | `get_sled_coverage` | single | none | Snapshot daily |
| Opportunities | `/api/ebuy/requests/` | `list_ebuy_requests` | page | `rfq_id` | Off by default (Medium plan and up, by arrangement); daily incremental on `issue_date_after` |
| Entities | `/api/entities/` | `list_entities` | page | `uei` | Snapshot weekly |
| Entities | `/api/exclusions/` | `list_exclusions` | page | `exclusion_key` | Daily incremental on `update_date_after`; monthly snapshot |
| IT and budget | `/api/itdashboard/` | `list_itdashboard_investments` | page | `uii` | Daily incremental on `updated_time_after`; monthly snapshot |
| IT and budget | `/api/budget/accounts/` (beta) | `list_budget_accounts` | page | `id` | Backfill by fiscal year; weekly refresh |
| IT and budget | `/api/budget/accounts/{id}/quarters/` and `/recipients/` | `get_budget_account_quarters`, `get_budget_account_recipients` | fan-out | none | Weekly, per account |
| News | `/api/news/award_announcements/` | none yet | page | `uuid` | Snapshot weekly |
| Awards | `/api/vehicles/` | `list_vehicles` | page | `uuid` | Snapshot weekly |
| Awards | `/api/vehicles/{uuid}/awardees/` | `list_vehicle_awardees` | fan-out | none | Weekly, per vehicle |
| Awards | `/api/gsa_elibrary_contracts/` | `list_gsa_elibrary_contracts` | page | `uuid` | Snapshot weekly |
| Awards | `/api/contracts/`, `/api/idvs/`, `/api/otas/`, `/api/otidvs/` | `list_contracts`, `list_idvs`, `list_otas`, `list_otidvs` | cursor | `key` | Backfill by fiscal year; daily incremental on `award_date_gte`; weekly refresh of current and prior FY; quarterly backfill |
| Awards | `/api/subawards/` | `list_subawards` | page | `key` | Backfill by fiscal year; weekly refresh |
| Assistance | `/api/assistance/grants/`, `/loans/`, `/direct_payments/`, `/other/` | none yet | page | `key` | Backfill by fiscal year, filter proven before each backfill; weekly refresh |
| Assistance | `/api/assistance/subgrants/` | none yet | page | `key` (report UUID) | Snapshot monthly |
| Off by default | `/api/lcats/`, IDV and entity LCATs, vehicle orders, entity budget flows, agencies, departments, offices | various | various | various | Premium budget, one request per parent, or deprecated |

**Not fanned out, because a parent collection already returns the rows:** IDV awards, child IDVs and
transactions; entity contracts, IDVs, OTAs, OTIDVs and subawards; agency awarding and funding contracts.
Downstream queries rebuild these links by joining on `key`, `uei` and agency codes. Entity budget flows stay
off by default, since they cost one request per UEI.

**Excluded:** webhook alerts, endpoints, event types and sample payloads; `/api/validate/` (POST); resolve and
attachment search; NAICS, PSC and entity metrics; `list_api_keys`; eBuy attachment URLs. `get_version` is
called once per run and stored as run metadata.

Sources: [SDK API reference](https://docs.makegov.com/sdks/python/api-reference/),
[API reference index](https://docs.makegov.com/api-reference/),
[assistance reference](https://docs.makegov.com/api-reference/assistance/),
[data dictionary](https://docs.makegov.com/data-dictionary/),
[single-page docs](https://docs.makegov.com/print_page/).

## Architecture

```mermaid
flowchart LR
    api["Tango API<br/>tango.dev/api<br/>~45 GET datasets<br/>100 rows per request"]
    subgraph ws["Workstation or server"]
        cli["tango-ingest CLI<br/>tango-python SDK, raw JSON kept<br/>limiter, retries, one dataset at a time"]
        out[("Output folder (default)<br/>./tango-data/<br/>raw/ + _manifests/")]
        cfg["Config and logs<br/>.env settings<br/>AWS profile, if S3<br/>logs/ run summaries"]
    end
    s3[("S3 bucket (optional)<br/>s3://bucket/tango<br/>same layout")]
    api --> cli
    cli <--> out
    cli <--> cfg
    cli -. "TANGO_OUTPUT=s3://..." .-> s3
```

The whole integration is one Python process on one machine. It writes to a local folder unless
`TANGO_OUTPUT` names an S3 prefix, and it runs one dataset at a time so the shared quota is never split
between workers.

All progress lives in the run manifests beside the data, wherever the output root is. With local output, the
same machine resumes; with S3 output, any machine with the same credentials can. Moving to a scheduled
container later means running the same command elsewhere; no code changes.

## Extraction strategy

Each dataset is described once in an endpoint registry, and one generic runner executes it in one of six
modes. Adding a dataset means adding a registry entry and a shape file, not code.

**Registry entry:** dataset name, SDK method or raw path, paging type, primary key, shape file, partition
parameter (such as `fiscal_year`), incremental parameter and lookback days, schedule, and minimum plan tier.

**Full shapes.** SDK calls return minimal default shapes, so a full extract names every field. For the 32
datasets the SDK models, `tango-ingest shapes` generates the shape from the SDK's own field schemas
(`tango.shapes.SchemaRegistry`): every field, with nested objects as `name(*)`, minus a short exclude list per
dataset (child lists loaded elsewhere, gated or very large text). The rest come from the data dictionary. If
the API rejects a field, the run turns `name(*)` into `name`, then drops it, and records each change in its
manifest.

**Modes:**

1. **Census:** one `limit=1` call per dataset reads `count` and `X-Results-CountType`, and estimates the
   requests a full pull needs.
2. **Backfill:** partitioned datasets walk every partition, newest first: fiscal years for awards, assistance
   and budget; months for notices, Federal Register and DIBBS. Before a backfill, two cheap calls prove the
   partition filter narrows results, so an ignored filter can never duplicate the whole dataset.
3. **Incremental:** query from `watermark − lookback` (default 7 days, 14 for awards) to today with the
   dataset's date filter. The overlap is safe because readers deduplicate on the primary key and keep the
   newest fetch.
4. **Refresh:** awards have no change timestamp, so edits to existing awards are invisible to a date filter.
   Refresh re-pulls the two newest partitions weekly; a quarterly backfill (or each Foundation bulk delivery)
   catches older edits.
5. **Snapshot:** datasets without partitions are pulled whole on their schedule.
6. **Fan-out:** child endpoints are called once per parent key, taken from the parent's latest finished run.
   After an incremental parent run, only changed parents are called.

**How requests are made.** Every request goes through the SDK's `TangoClient`: its API-key handling, base URL,
HTTP session and exception types. The SDK's typed `list_*` methods convert dates and decimals into Python
objects, so the tool sends GETs on the SDK's session and keeps the JSON exactly as returned. Paging follows the
API's `next` link, which carries either the page number or the cursor.

**Deletes.** Each snapshot run lists the keys missing since the previous snapshot in its manifest.
Incremental runs cannot see deletes, so the periodic full refresh runs the same check.

## Output layout and formats

Each run writes raw files and a manifest under one output root: `./tango-data` by default, or an S3 prefix
such as `s3://my-bucket/tango` when `TANGO_OUTPUT` says so. The layout is the same in both, and readers use
only runs whose manifest says `complete`.

```
<output root>/                    ./tango-data  (default)  or  s3://<bucket>/tango
  raw/<dataset>/mode=<backfill|incremental|snapshot|refresh|fanout>/ingest_date=YYYY-MM-DD/run_id=<id>/
      partition=<p>/part-<p>-<first_page>.jsonl.gz
  _manifests/<dataset>/run_id=<id>.json     progress, checkpoint and watermark for that run
  _census/census-<timestamp>.json
```

- **Raw records:** gzipped JSON Lines, one record per line, wrapped as `{"_meta": {...}, "record": {...}}`.
  `_meta` holds run ID, dataset, request URL and parameters, page or cursor, shape version, SDK version and
  fetch time; `record` is untouched.
- **Deterministic file names:** a part file is named by partition and first page, so a re-run overwrites
  rather than duplicates.
- **The run manifest is the checkpoint:** one small JSON file per run, rewritten after every part file is
  written. It holds mode, filters, shape version, files written with size and SHA-256, rows, requests used,
  the next page or cursor per partition, a heartbeat time and a status: `running`, `paused_quota`, `failed`
  or `complete`.
- **Watermarks:** an incremental run starts from the `window_end` in the dataset's latest `complete`
  manifest. No separate state store exists anywhere.
- **Safe local writes:** each file is written to a `.tmp` name and renamed into place, so a crash never
  leaves a half-written part file or manifest. S3 uploads are already all-or-nothing per object.
- **Switching destinations:** because the layouts match, `aws s3 sync ./tango-data s3://my-bucket/tango`
  moves a local history to S3, manifests included; later runs can then point at S3 and resume.
- **When S3 is the destination:** versioning on, Block Public Access on, default encryption (SSE-S3, or
  SSE-KMS if policy requires), and optionally a lifecycle rule moving raw objects to Glacier Instant
  Retrieval after 90 days.
- **Later, optional:** a `tango-ingest compact` command, or an Athena CTAS query on S3, turns raw into Parquet
  or Iceberg tables partitioned by fiscal year. The raw layout does not change.

## Rate limits, retries and resumability

One limiter for the whole account keeps every run inside the quota, and page-level checkpoints let any run
resume where it stopped. The SDK does not retry, so this layer is ours to build.

| Condition | Response |
| --- | --- |
| Burst window nearly spent (`X-RateLimit-Burst-Remaining` low) | Token bucket paces calls to the burst limit, 100 a minute on Small to Large |
| 429, burst window | Sleep `wait_in_seconds`, capped at 120 s, then retry |
| 429, daily window, or a wait over 1 hour | Save checkpoint, end the run as `paused_quota`, resume after 00:00 UTC |
| 5xx, timeout or connection error | Exponential backoff with jitter, 1 s doubling to 60 s, at most 10 attempts |
| 403 `tier_required` | Mark the dataset `skipped_tier`, alert once, continue with the next dataset |
| 404 on a child key | Log the key and continue |
| 400 on a filter or shape | Repair the shape if fields were rejected; otherwise fail that dataset only |

- **Daily budget allocator:** at the start of each run, read the daily remaining count from the rate-limit
  headers. Reserve a share for incremental refreshes (30% as a starting default) and give the rest to the
  backfill queue in priority order.
- **One process, one dataset at a time:** limits are per account and shared by every key, so extra workers
  add no throughput. The CLI refuses to start a dataset whose latest manifest is `running` with a heartbeat
  under 10 minutes old.
- **Checkpoints in the manifest:** after each part file is written, the run manifest is rewritten with the
  next page or cursor. On start, the CLI reads the dataset's latest manifest; if it is not `complete`, the run
  continues from there.
- **Machine sleeps or reboots:** rerun the same command; it resumes from the last written part. With S3
  output, another machine with the same credentials can resume it too. Long backfills run inside `tmux` or
  `nohup` so a closed terminal does not stop them.
- **Idempotency:** deterministic file names and a manifest marked `complete` only at the end make re-running
  any run ID safe; readers deduplicate on the key.
- **Page drift:** page-number paging over live data can skip or repeat rows when records arrive mid-walk.
  Narrow partitions, a stable `ordering` parameter, key deduplication and count reconciliation contain it.

## Code structure

One Python package holds the client wrapper, paginators, output writer and run manifests; datasets live in
config, and progress lives beside the data. Local and S3 output share one code path through `fsspec`, so the
destination is a setting, not a code branch.

```
tanGoz-v1/
  pyproject.toml          # tango-python>=1.21, httpx, fsspec, typer, python-dotenv, PyYAML; extra [s3] adds s3fs
  .env.example            # TANGO_API_KEY, TANGO_OUTPUT (default ./tango-data), AWS_PROFILE if S3
  config/
    endpoints.yaml        # the endpoint registry, one entry per dataset
    shapes/               # one full shape per dataset (generated or from the data dictionary)
  src/tango_ingest/
    client.py             # SDK TangoClient + raw-JSON GET, retries, error mapping
    limiter.py            # burst pacing, daily quota reserve, per-run request budget
    runner.py             # runs one dataset in one mode: partitions, pages, fan-out, checkpoints
    output.py             # local folder or S3 via fsspec; atomic writes
    manifest.py           # run manifests: checkpoint, heartbeat lock, watermark
    checks.py             # completeness, primary key, schema drift, volume, deletes
    scheduler.py          # what run --due runs, in which order
    census.py, status.py, shapes.py, registry.py, settings.py, alerts.py, cli.py
  tests/                  # fake Tango API on httpx.MockTransport; memory:// stands in for S3
  docs/                   # PLAN.md, DATA_MODEL.md
```

A registry entry for contracts:

```yaml
contracts:
  group: awards
  path: /api/contracts/
  sdk_method: list_contracts
  sdk_model: Contract          # shape generated from the SDK schema
  key: key
  paging: cursor
  partition: {kind: fiscal_year, param: fiscal_year}
  incremental: {params: [award_date_gte], lookback_days: 14}
  schedule: {incremental: daily, refresh: weekly, backfill: quarterly}
  priority: 40
```

Behaviours worth knowing:

- A part file is written every 10,000 rows; only then is the manifest's checkpoint advanced, so a crash
  re-fetches at most one part's pages.
- When a partition's count was an estimate, one `exact=true` call replaces it before the completeness check.
- On local output, the tool estimates the bytes a partition needs from bytes per row so far and stops before
  the disk fills.
- The test suite drives a fake Tango API through paging, cursors, 429s, 5xx, tier gates, shape repair, resume
  after a crash, fan-out and S3-style output, and runs the whole shipped registry end to end.

Code, setup instructions and the data model are in this repository: `README.md`, `docs/DATA_MODEL.md` and
this plan as `docs/PLAN.md`.

## Running it from the command line

Everything runs through one command, `tango-ingest`, on any machine with Python 3.12 and network access to
Tango. With default settings it needs no AWS account at all.

Setup, once per machine:

```bash
git clone https://github.com/ragzzy/tanGoz-v1.git && cd tanGoz-v1
pipx install .                             # or: uv tool install .
cp .env.example .env                       # set TANGO_API_KEY; output defaults to ./tango-data
```

Optional, to write to S3 instead:

```bash
pipx install '.[s3]' --force              # adds S3 support (s3fs)
aws configure sso --profile tango-ingest   # or any profile with write access to the prefix
# then in .env:  TANGO_OUTPUT=s3://my-bucket/tango   AWS_PROFILE=tango-ingest
# or per run:    tango-ingest --output s3://my-bucket/tango run --due
```

Everyday commands:

```bash
tango-ingest census                          # counts per dataset, request budget estimate
tango-ingest run --due                       # everything the registry says is due today
tango-ingest incremental notices             # one dataset, one mode
tango-ingest backfill contracts --fy 2024    # one partition; resumes if interrupted
tango-ingest backfill --queue                # spend leftover quota on the backfill queue
tango-ingest status                          # freshness, last run and quota left per dataset
tango-ingest verify contracts                # data quality checks on the latest run
```

- **Credentials:** `TANGO_API_KEY` comes from `.env` or the environment. AWS credentials are needed only for
  S3 output and come from a named profile or SSO session. `.env` is in `.gitignore`, and nothing secret is
  committed.
- **Disk space (local output):** `census` gives row counts, and the first partition's manifest gives bytes
  per 10,000 rows. From those, the tool estimates a partition's size and refuses to start one that will not
  fit on the disk.
- **Least privilege (S3 output):** the AWS identity needs only `s3:PutObject`, `s3:GetObject` and
  `s3:ListBucket` on the `tango/` prefix, plus `kms:GenerateDataKey` if the bucket uses SSE-KMS.
- **Scheduling, optional:** until it runs by hand comfortably, skip it. Then one cron line (Linux, macOS) or
  Task Scheduler entry (Windows) calls `tango-ingest run --due` shortly after 00:00 UTC, when the daily quota
  resets: 6 pm Central Standard Time.
- **Long runs:** a run that spends the full Large-plan quota takes about four hours. Use `tmux` or `nohup`
  and keep the machine from sleeping.
- **Testing:** quota is per Tango account, so development uses a separate Tango account and key. Otherwise
  test runs eat production quota.
- **Growing later:** if a workstation stops being enough, the same command runs unchanged in a container
  under any scheduler, with `TANGO_OUTPUT` pointing at S3.

## Monitoring and data quality

Every run prints a summary and writes a log and a manifest; a run is marked `complete` only after its checks
pass.

**Run summary, per dataset (console, `logs/` and manifest):** requests used, daily quota remaining, rows
written, files and bytes, throttled and retried requests.

**Alerts, optional:** the command exits non-zero on failure, so cron can mail its output. A Slack or Teams
webhook URL in `.env` posts failures, quota exhaustion and `tier_required` responses. `tango-ingest status`
flags any dataset older than twice its schedule.

| Check | Rule | On failure |
| --- | --- | --- |
| Completeness | Rows written match the API `count` (within 0.1% or 2 rows, for records that change mid-walk); estimates are first replaced by one exact count | Manifest marked `failed_check`; re-run the partition |
| Primary key | Non-null and unique within each partition | Duplicates listed in the manifest |
| Schema drift | Requested fields missing from the payload, or payload fields not requested | Warning; raw still lands |
| Volume | Snapshot row count within 10% of the previous snapshot | Manifest marked `needs_review` |
| Deletes | Keys in the previous snapshot that this one lacks | Listed in a `.deleted.json` file beside the manifest |
| Freshness | Last finished run no older than twice the dataset's shortest schedule | Flagged STALE in `status` |

`tango-ingest verify <dataset>` re-runs the checks on the latest finished run. Each manifest records run ID,
shape version, SDK version, API version, retries and throttled requests for lineage.

## Delivery phases

One data engineer can build and hand over the CLI in about seven weeks; the award backfill keeps running
after that for as long as the plan's quota requires.

```mermaid
gantt
    title Build takes about seven weeks; the backfill is the long pole (estimate)
    dateFormat  YYYY-MM-DD
    axisFormat  W%W
    section Delivery
    0 Discovery and access (gate: plan tier confirmed)            :p0, 2027-01-04, 7d
    1 Extraction framework (gate: killed run resumes cleanly)     :p1, after p0, 14d
    2 Reference and small sets (gate: DQ checks pass)             :p2, after p1, 7d
    3 High-volume backfill (gate: counts reconcile to API)        :crit, p3, after p2, 14d
    4 Status, checks and cron (gate: a week of clean daily runs)  :p4, after p2, 14d
    5 Runbook and handover (gate: local and S3 runs both pass)    :p5, after p4, 7d
```

The dates in the chart are placeholders for "week 1" onward; phase 4 starts alongside the backfill.

- **Phase 0, discovery and access:** buy or confirm the plan, export the OpenAPI spec, run the census, size
  the request budget, check data-use terms, choose the output folder; a bucket and AWS profile only if S3 is
  wanted.
- **Phase 1, extraction framework:** client wrapper, limiter, paginators, local and S3 output writer, run
  manifests as checkpoints, and tests; one fiscal year of contracts as the pilot.
- **Phase 2, reference and small sets:** reference, legal, opportunities, SLED, IT Dashboard and budget
  datasets, end to end with data quality checks.
- **Phase 3, high-volume backfill:** contracts, IDVs, OTAs, OTIDVs, subawards, assistance and entities,
  partition by partition. Run time is rows ÷ (daily requests × 100); on the Large plan, 10 million rows take
  at least 4 days.
- **Phase 4, status, checks and cron:** `status` and `verify` commands, budget allocator, optional webhook
  alerts and a cron entry.
- **Phase 5, runbook and handover:** runbook, one end-to-end run with S3 output, resuming an interrupted run
  from its manifest, and notes for moving to a scheduler later.

## Risks and open questions

The biggest risk is quota: on any individual plan, a full award history may take weeks of nightly runs, so the
plan tier should be settled before phase 3.

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Daily quota too small for award history | Backfill runs for weeks; refreshes starve | Census first; Enterprise for the backfill window, or Foundation bulk files for history plus API for deltas |
| Local disk fills up | Backfill stops partway | Size estimate from census and the first partition; free-space check before each partition; switch `TANGO_OUTPUT` to S3 if needed |
| Local disk fails or the machine is lost | Downloaded history is gone and must be fetched again, spending quota | Regular backup of `./tango-data`, or `aws s3 sync` to a bucket, or S3 output from the start |
| Runs depend on one workstation | Missed runs when it sleeps, reboots or is off | Progress saved in the manifest after every part file; rerun resumes; the same command moves to a server or container unchanged |
| Credentials on a personal machine | Tango key leak, or over-broad S3 access when S3 is used | `.env` never committed; AWS profile or SSO limited to the `tango/` prefix; rotate the Tango key on a schedule |
| No last-modified field on awards | Edits to older awards are missed between full refreshes | Weekly current-FY re-pull, quarterly full refresh; document the lag for analysts |
| SDK gaps (assistance awards, subgrants, announcements, global LCATs) | Methods may change when the SDK adds them | Same request path for every endpoint; shapes from the data dictionary until the SDK models them |
| Minimal default shapes | Silent loss of fields | Explicit full shape per dataset; drift check on every run |
| Tier-gated endpoints and fields (eBuy, IT Dashboard business cases, appeal decision text, LCATs) | 403s or missing fields | Registry `min_tier`; skip and warn, never fail the run |
| Beta endpoints (SLED, Budget) | Field or path changes | Pin shape versions; raw lands as returned; drift warnings |
| Page drift on page-number endpoints | Skipped or repeated rows | Narrow partitions, stable ordering, key dedupe, count checks |

Open questions:

- [ ] Which Tango plan will this run on, and will MakeGov raise limits or supply Foundation bulk files for the
  backfill?
- [ ] Which base URL is canonical for API keys: `https://tango.dev/api/` or the SDK default
  `https://tango.makegov.com`?
- [ ] Can we get the OpenAPI spec from the API Explorer to confirm the filters of the endpoints the SDK does
  not model yet (assistance awards, subgrants, award announcements)?
- [ ] Do Tango's terms allow storing its enriched fields in our own warehouse, and for which internal users?
- [ ] How far back does the business need award history: all fiscal years or a recent window?
- [ ] When curated tables are needed, should they be Iceberg tables in Athena, or will an existing warehouse
  (Redshift, Snowflake) read raw directly?
- [ ] Will the data stay on the workstation long term, or move to S3 once the award backfill starts? The local
  disk must hold the full history otherwise.

# tango-ingest

A command-line tool that downloads every read-only dataset of the [Tango API](https://tango.dev) by MakeGov
(federal contracts, IDVs, subawards, financial assistance, entities, opportunities, protests, budget and
reference data) to a local folder, or optionally to Amazon S3. It is built on the official
[`tango-python`](https://docs.makegov.com/sdks/python/) SDK and runs on any workstation.

- **About 45 datasets**, each described once in [`config/endpoints.yaml`](config/endpoints.yaml).
- **Full first load, then incremental refreshes** on a daily, weekly, monthly or quarterly schedule.
- **Resumable:** progress is saved after every 10,000 rows; rerun the same command after a crash, a reboot or
  a spent daily quota and it carries on.
- **Quota-aware:** paces calls to the per-minute limit and stops cleanly before the daily limit, keeping a
  share for scheduled refreshes.
- **Raw data kept exactly as the API returned it**, as gzipped JSON Lines, with a manifest per run.
- **No webhooks and no POST calls.**

More detail: [docs/PLAN.md](docs/PLAN.md) (design and plan) and [docs/DATA_MODEL.md](docs/DATA_MODEL.md)
(how the Tango objects are laid out and linked).

---

## 1. Set up from scratch

### What you need

| Need | Version | Why |
| --- | --- | --- |
| Python | 3.12 or newer | The `tango-python` SDK requires 3.12+ |
| git | any | To get this repository |
| A Tango API key | | From your account profile at [tango.makegov.com](https://tango.makegov.com/accounts/profile/) |
| pipx or uv (recommended) | any | Installs the command in its own environment |
| AWS CLI v2 (only for S3 output) | any | To sign in to AWS with a named profile or SSO |

Install Python if you don't have 3.12+ (`python3 --version` to check):

- **macOS:** `brew install python@3.12 pipx` (with [Homebrew](https://brew.sh)), then `pipx ensurepath`.
- **Ubuntu/Debian:** `sudo apt install python3.12 python3.12-venv pipx` (on older releases use the
  [deadsnakes PPA](https://launchpad.net/~deadsnakes/+archive/ubuntu/ppa) or `uv python install 3.12`), then
  `pipx ensurepath`.
- **Windows:** `winget install Python.Python.3.12`, then `py -m pip install --user pipx` and
  `py -m pipx ensurepath`. Open a new terminal afterwards.
- **Any OS, with uv:** `curl -LsSf https://astral.sh/uv/install.sh | sh` (or see
  [uv's install page](https://docs.astral.sh/uv/getting-started/installation/)); uv downloads Python for you.

### Install

```bash
git clone https://github.com/ragzzy/tanGoz-v1.git
cd tanGoz-v1

pipx install .            # or: uv tool install .
# with S3 support:        pipx install '.[s3]'     or: uv tool install '.[s3]'
```

The Python packages installed with it are `tango-python` (the official SDK), `httpx`, `fsspec`, `typer`,
`python-dotenv` and `PyYAML`; the `[s3]` extra adds `s3fs`.

Prefer a plain virtual environment? That works too:

```bash
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e '.[s3]'
```

### Configure

```bash
cp .env.example .env
```

Open `.env` and set your key. Everything else has a sensible default.

```ini
TANGO_API_KEY=your-key-here
TANGO_OUTPUT=./tango-data
```

`.env` is in `.gitignore`; never commit it. The tool reads `.env` from the folder you run it in (or the file
passed with `--env-file`), and real environment variables take precedence.

### Check it works

```bash
tango-ingest --version             # tango-ingest 0.1.0 (tango-python 1.21.0)
tango-ingest datasets              # the enabled datasets and their schedules
tango-ingest run --due --dry-run   # what would run now, without calling the API
tango-ingest census                # one call per dataset: row counts and requests needed
```

`census` costs one request per dataset and tells you how many requests a full pull needs and how many days
that is at your daily quota. Run it before the first big load.

---

## 2. Run it

### The everyday command

```bash
tango-ingest run --due
```

This is the only command you need day to day. It:

1. Resumes any run that stopped early (quota, crash, reboot).
2. Runs everything whose schedule is due: reference data, incrementals, snapshots, refreshes and fan-outs.
3. Spends what is left of the daily quota on backfills, keeping a reserve (30% by default) for tomorrow's
   scheduled runs.

The first time, every dataset needs an initial load, so the first few runs mostly backfill. When the daily
quota runs out it stops cleanly with exit code 3; run it again the next day (after 00:00 UTC) and it resumes.

### Command reference

Global options go before the command: `tango-ingest [--output PATH] [--env-file FILE] [--config-dir DIR] [-v] COMMAND`.

| Command | What it does |
| --- | --- |
| `datasets [--all]` | List datasets, paths, keys and schedules (`--all` includes those off by default) |
| `census [NAMES...] [--exact]` | Count rows per dataset and estimate the requests a full pull needs |
| `run --due [--dry-run] [--max-requests N]` | Run everything that is due (see above) |
| `snapshot NAME` | Pull a whole dataset |
| `backfill NAME [--fy 2024 ...] [--month 2024-01 ...]` | Pull every partition (fiscal years or months), newest first, or just the ones named |
| `backfill --queue` | Work through every backfill that is due |
| `refresh NAME` | Re-pull the newest partitions (current and prior fiscal year, or last two months) |
| `incremental NAME [--since YYYY-MM-DD]` | Pull rows added or changed since the last finished run, minus a few lookback days |
| `fanout NAME` | Call a child endpoint once per key of the parent's latest finished run |
| `status [--all]` | Last run, freshness and quota left per dataset; STALE when older than twice its schedule |
| `verify NAME [--light]` | Re-run the data quality checks on the latest finished run |
| `shapes [--check]` | Regenerate full shape files from the installed SDK's schemas |

Options shared by the single-dataset commands: `--fresh` (start a new run instead of resuming),
`--force` (ignore another run's lock) and `--max-requests N` (stop after N requests).

Examples:

```bash
tango-ingest snapshot organizations
tango-ingest backfill contracts --fy 2026 --fy 2025
tango-ingest incremental notices --since 2026-11-01
tango-ingest --output s3://my-bucket/tango run --due --max-requests 5000
```

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Done (a dataset your plan doesn't include is skipped and reported, not an error) |
| 1 | A dataset failed or failed a data quality check; see the log |
| 2 | Usage error (unknown dataset, no watermark yet, bad option) |
| 3 | Paused: the daily quota or `--max-requests` ran out; rerun later to resume |
| 4 | Locked: another copy is working on this dataset right now |

---

## 3. Where the data goes

```
tango-data/                                   (or s3://my-bucket/tango/)
  raw/<dataset>/mode=<mode>/ingest_date=YYYY-MM-DD/run_id=<id>/partition=<p>/part-<p>-<first_page>.jsonl.gz
  _manifests/<dataset>/run_id=<id>.json        progress, checkpoint, checks and watermark of each run
  _census/census-<timestamp>.json
logs/tango-ingest-YYYYMMDD.log
```

Each line of a part file is `{"_meta": {...}, "record": {...}}`: `record` is the API's object, untouched;
`_meta` says which run, page and request it came from. See [docs/DATA_MODEL.md](docs/DATA_MODEL.md) for every
dataset's key, links and fields.

Read only runs whose manifest says `complete` (or `needs_review`), and deduplicate on the dataset's key.
In Python:

```python
from tango_ingest.manifest import FINISHED, latest
from tango_ingest.output import Output

out = Output("./tango-data")                          # or "s3://my-bucket/tango"
run = latest(out, "contracts", statuses=FINISHED)
for f in run.data["files"]:
    for row in out.iter_records(f["path"]):
        contract = row["record"]
        print(contract["key"], contract.get("award_date"))
```

With [DuckDB](https://duckdb.org):

```sql
SELECT record.key, record.piid, record.award_date, record.recipient.uei AS recipient_uei
FROM read_json('tango-data/raw/contracts/**/*.jsonl.gz', format = 'newline_delimited');
```

---

## 4. Writing to S3 instead (optional)

1. Install with the extra: `pipx install '.[s3]'` (or `pip install -e '.[s3]'`).
2. Create a bucket with versioning on, Block Public Access on and default encryption.
3. Give an AWS identity only what it needs on the prefix:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": "arn:aws:s3:::my-bucket",
        "Condition": {"StringLike": {"s3:prefix": ["tango/*"]}}},
       {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"],
        "Resource": "arn:aws:s3:::my-bucket/tango/*"}
     ]
   }
   ```

   Add `kms:GenerateDataKey` and `kms:Decrypt` on the key if the bucket uses SSE-KMS.
4. Sign in: `aws configure sso --profile tango-ingest` (or any named profile).
5. In `.env`: `TANGO_OUTPUT=s3://my-bucket/tango` and `AWS_PROFILE=tango-ingest`. Or pass
   `--output s3://my-bucket/tango` on a single run.

The layout is identical, so a local history can move to S3 at any time and later runs resume there:

```bash
aws s3 sync ./tango-data s3://my-bucket/tango
```

With S3 output, any machine with the same credentials can pick up a run another machine started.

---

## 5. Schedule it (optional)

The daily quota resets at 00:00 UTC. Run shortly after.

**Linux or macOS (cron):** `crontab -e`, then (times are the machine's local time; 18:15 is 00:15 UTC in US
Central Standard Time):

```cron
15 18 * * * cd /path/to/tanGoz-v1 && $HOME/.local/bin/tango-ingest run --due >> logs/cron.log 2>&1
```

**Windows (Task Scheduler):**

```powershell
$action  = New-ScheduledTaskAction -Execute "tango-ingest.exe" -Argument "run --due" -WorkingDirectory "C:\path\to\tanGoz-v1"
$trigger = New-ScheduledTaskTrigger -Daily -At 6:15pm
Register-ScheduledTask -TaskName "tango-ingest" -Action $action -Trigger $trigger
```

A run that spends a full Large-plan quota (25,000 requests at 100 a minute) takes about four hours, so keep
the machine awake. For long manual backfills, use `tmux` or `nohup` so closing the terminal doesn't stop them.
Set `TANGO_ALERT_WEBHOOK` to a Slack or Teams incoming-webhook URL to hear about failures and pauses.

---

## 6. Settings

All settings are environment variables (or lines in `.env`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `TANGO_API_KEY` | (required) | Your Tango API key, sent as `X-API-KEY` |
| `TANGO_OUTPUT` | `./tango-data` | Output root: a folder or `s3://bucket/prefix` |
| `TANGO_BASE_URL` | `https://tango.makegov.com` | API host (the SDK default; the docs also show `https://tango.dev`) |
| `TANGO_DAILY_RESERVE_PCT` | `30` | Share of the daily quota backfills leave for scheduled runs |
| `TANGO_FIRST_FY` | `2000` | Oldest fiscal year for fiscal-year backfills |
| `TANGO_PART_ROWS` | `10000` | Rows per part file, and how often progress is saved |
| `TANGO_PAGE_LIMIT` | `100` | Rows per API request (the API's maximum is 100) |
| `TANGO_BURST_PER_MINUTE` | `100` | Starting pace; adjusted to `X-RateLimit-Burst-Limit` once known |
| `TANGO_MAX_WAIT_SECONDS` | `120` | Longest wait after a per-minute 429 before retrying |
| `TANGO_LOCK_MINUTES` | `10` | A run with a heartbeat newer than this blocks a second copy |
| `TANGO_LIGHT_CHECKS` | `false` | Skip checks that re-read the data files |
| `TANGO_ALERT_WEBHOOK` | (none) | Slack or Teams incoming-webhook URL |
| `TANGO_LOG_DIR` | `./logs` | Log folder |
| `TANGO_CONFIG_DIR` | bundled `config/` | Use your own `endpoints.yaml` and shapes |
| `AWS_PROFILE` | (none) | AWS profile for S3 output |

### Choosing datasets and schedules

Edit [`config/endpoints.yaml`](config/endpoints.yaml): set `enabled: false` to skip a dataset, change a
cadence under `schedule`, or switch on one that is off by default (eBuy, LCATs, vehicle orders, entity
budget flows, deprecated agencies, departments and offices). To use your edited copy from another folder,
set `TANGO_CONFIG_DIR`. After changing `shape_exclude` or upgrading the SDK, run `tango-ingest shapes`.

---

## 7. Troubleshooting

| You see | What it means | What to do |
| --- | --- | --- |
| `Paused: daily quota down to ...` (exit 3) | The daily limit, minus the reserve, is spent | Nothing; `run --due` resumes after 00:00 UTC |
| `... is still running (heartbeat ...)` (exit 4) | Another copy is working on that dataset | Wait; after a crash, the lock expires in 10 minutes or use `--force` |
| `skipped_tier` in the summary | Your plan doesn't include that endpoint | Upgrade, or set `enabled: false` |
| `API rejected shape fields ...` in the log | A field in the shape isn't served | Handled automatically; the change is listed in the manifest's `shape.changes` |
| `filter ... did not narrow results` | The partition filter isn't supported for that endpoint | Change the dataset to `schedule: {snapshot: ...}` without `partition` |
| `... GB needed ... free` | The local disk is too small for the partition | Free space, or set `TANGO_OUTPUT` to S3 |
| `... has no finished run to start from` | An incremental needs a first full load | Run the `snapshot` or `backfill` it suggests, or pass `--since` |
| HTTP 401 | Missing or wrong API key | Check `TANGO_API_KEY` in `.env` |

Every run's manifest under `_manifests/<dataset>/` records its status, files, row counts, requests, retries,
quota left and data quality checks.

---

## 8. Development

```bash
uv venv --python 3.12 && uv pip install -e '.[dev,s3]'
.venv/bin/pytest                         # fake Tango API; no key or network needed
.venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests
.venv/bin/tango-ingest shapes --check    # shape files match the installed SDK
.venv/bin/python scripts/field_reference.py   # field reference section of docs/DATA_MODEL.md
```

The tests drive a fake Tango API (on `httpx.MockTransport`) through page and cursor paging, partition
filters, 429s and 5xx errors, tier gates, shape repair, resume after a crash or a spent quota, fan-out,
S3-style output (`memory://`) and the whole shipped registry end to end.

### How it works, in one paragraph

`run --due` asks the scheduler what is due, then the runner pulls each dataset: it splits the work into
partitions (fiscal years, months or a date window), walks each partition by following the API's `next` link,
writes a part file every 10,000 rows, and rewrites the run manifest each time with the next page or cursor.
All requests go through the SDK's `TangoClient` session; the JSON is kept exactly as returned. See
[docs/PLAN.md](docs/PLAN.md) for the full design.

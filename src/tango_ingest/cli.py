"""The `tango-ingest` command."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer

from . import __version__
from .alerts import notify
from .census import census as run_census
from .checks import verify as run_verify
from .client import TangoGateway
from .limiter import Limiter, QuotaExhausted
from .manifest import FINISHED, SKIPPED_TIER, Locked, utcnow
from .output import Output
from .registry import Registry
from .runner import DiskFull, FilterIgnored, Runner, UsageError
from .scheduler import plan_due, run_due
from .settings import Settings
from .shapes import generate_shape, parse_shape_file, shape_file, write_generated_shapes
from .status import dataset_status

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_PAUSED, EXIT_LOCKED = 0, 1, 2, 3, 4

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Download every read-only Tango API dataset to a local folder (default) or S3.",
)
log = logging.getLogger("tango_ingest")


@dataclass
class State:
    settings: Settings
    registry: Registry

    _output: Output | None = None

    @property
    def output(self) -> Output:
        if self._output is None:
            self._output = Output(self.settings.output)
        return self._output

    def gateway(self, budget: int | None = None, reserve_pct: int = 0) -> TangoGateway:
        limiter = Limiter(per_minute=self.settings.burst_per_minute, budget=budget, reserve_pct=reserve_pct)
        return TangoGateway(
            self.settings.api_key,
            self.settings.base_url,
            limiter,
            max_wait_seconds=self.settings.max_wait_seconds,
        )

    def runner(self, gateway: TangoGateway, api_version: str | None = None) -> Runner:
        return Runner(self.settings, self.registry, self.output, gateway, api_version=api_version)


def _setup_logging(log_dir: str, verbose: bool) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    root.addHandler(console)
    try:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(Path(log_dir) / f"tango-ingest-{utcnow():%Y%m%d}.log")
        handler.setFormatter(fmt)
        root.addHandler(handler)
    except OSError as exc:
        log.warning("cannot write logs to %s: %s", log_dir, exc)
    for noisy in ("httpx", "httpcore", "botocore", "s3fs", "aiobotocore", "fsspec"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _table(rows: list[dict[str, Any]], columns: list[str]) -> None:
    if not rows:
        typer.echo("(nothing to show)")
        return
    text = [[("" if r.get(c) is None else str(r.get(c))) for c in columns] for r in rows]
    widths = [max(len(c), *(len(t[i]) for t in text)) for i, c in enumerate(columns)]
    typer.echo("  ".join(c.ljust(w) for c, w in zip(columns, widths, strict=True)))
    typer.echo("  ".join("-" * w for w in widths))
    for t in text:
        typer.echo("  ".join(v.ljust(w) for v, w in zip(t, widths, strict=True)))


def _state(ctx: typer.Context) -> State:
    return ctx.obj


def _version_callback(value: bool) -> None:
    if value:
        import tango

        typer.echo(f"tango-ingest {__version__} (tango-python {tango.__version__})")
        raise typer.Exit()


@app.callback()
def options(
    ctx: typer.Context,
    output: Annotated[
        str | None,
        typer.Option("--output", "-o", help="Output root: a folder, or s3://bucket/prefix. Overrides TANGO_OUTPUT."),
    ] = None,
    config_dir: Annotated[
        str | None, typer.Option("--config-dir", help="Folder holding endpoints.yaml and shapes/.")
    ] = None,
    env_file: Annotated[str | None, typer.Option("--env-file", help="Settings file. Default: .env")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging.")] = False,
    version: Annotated[
        bool, typer.Option("--version", callback=_version_callback, is_eager=True, help="Show versions.")
    ] = False,
) -> None:
    settings = Settings.load(output=output, config_dir=config_dir, env_file=env_file)
    _setup_logging(settings.log_dir, verbose)
    ctx.obj = State(settings=settings, registry=Registry.load(settings.config_dir))


def _run_one(state: State, name: str, mode: str, budget: int | None, **kwargs: Any) -> int:
    reserve = state.settings.daily_reserve_pct if mode == "backfill" else 0
    gateway = state.gateway(budget=budget, reserve_pct=reserve)
    try:
        manifest = state.runner(gateway).run(name, mode, **kwargs)
    except QuotaExhausted as exc:
        typer.echo(f"Paused: {exc.reason}. Rerun the same command after the quota resets to resume.")
        notify(state.settings.alert_webhook, f"tango-ingest {name} {mode} paused: {exc.reason}")
        return EXIT_PAUSED
    except Locked as exc:
        typer.echo(str(exc))
        return EXIT_LOCKED
    except (UsageError, KeyError) as exc:
        typer.echo(f"Error: {exc}")
        return EXIT_USAGE
    except (FilterIgnored, DiskFull) as exc:
        typer.echo(f"Error: {exc}")
        notify(state.settings.alert_webhook, f"tango-ingest {name} {mode} stopped: {exc}")
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001
        log.exception("%s %s failed", name, mode)
        notify(state.settings.alert_webhook, f"tango-ingest {name} {mode} failed: {exc}")
        return EXIT_FAILED
    data = manifest.data
    http = data.get("http") or {}
    mb = sum(f["bytes"] for f in data["files"]) / 1e6
    typer.echo(
        f"{name} {mode}: {data['status']}, {data['rows']} rows in {len(data['files'])} files ({mb:.1f} MB), "
        f"{data['requests']} requests ({http.get('throttled', 0)} throttled, {http.get('retries', 0)} retried), "
        f"daily quota left {(data.get('quota') or {}).get('daily_remaining')}, run {data['run_id']}"
    )
    if manifest.status == SKIPPED_TIER:
        notify(state.settings.alert_webhook, f"tango-ingest {name}: skipped, plan tier required")
        return EXIT_OK
    return EXIT_OK if manifest.status in FINISHED else EXIT_FAILED


# ---------------------------------------------------------------------- commands

BudgetOpt = Annotated[
    int | None, typer.Option("--max-requests", help="Stop after this many API requests in this invocation.")
]
FreshOpt = Annotated[bool, typer.Option("--fresh", help="Start a new run instead of resuming an unfinished one.")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Ignore another run's heartbeat lock.")]


@app.command()
def datasets(
    ctx: typer.Context,
    all_: Annotated[bool, typer.Option("--all", help="Include datasets that are off by default.")] = False,
) -> None:
    """List the datasets in the registry."""
    rows = []
    for ds in _state(ctx).registry:
        if ds.enabled or all_:
            rows.append(
                {
                    "dataset": ds.name,
                    "group": ds.group,
                    "path": ds.fanout.path if ds.fanout else ds.path,
                    "key": ds.key,
                    "schedule": ", ".join(f"{m}:{c}" for m, c in ds.schedule.items()),
                    "enabled": "yes" if ds.enabled else "no",
                }
            )
    _table(rows, ["dataset", "group", "path", "key", "schedule", "enabled"])


@app.command()
def census(
    ctx: typer.Context,
    names: Annotated[list[str] | None, typer.Argument(help="Datasets to count. Default: all enabled.")] = None,
    exact: Annotated[bool, typer.Option("--exact", help="Ask for exact counts (slower).")] = False,
) -> None:
    """Count rows per dataset and estimate the requests a full pull needs."""
    state = _state(ctx)
    chosen = [state.registry.get(n) for n in names] if names else state.registry.enabled()
    gateway = state.gateway()
    report = run_census(gateway, chosen, state.output, exact=exact, page_limit=state.settings.page_limit)
    _table(report["datasets"], ["dataset", "count", "count_type", "requests_for_full_pull", "note"])
    typer.echo(f"\nRequests for a full pull of these datasets: {report['total_requests_for_full_pull']:,}")
    if report.get("days_at_full_quota") is not None:
        typer.echo(f"Days at your full daily quota ({report['daily_limit']:,}): {report['days_at_full_quota']}")


@app.command()
def run(
    ctx: typer.Context,
    due: Annotated[bool, typer.Option("--due", help="Run everything the registry says is due today.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show what is due without calling the API.")] = False,
    budget: BudgetOpt = None,
) -> None:
    """Run every due dataset: resumes first, then scheduled runs, then backfills with leftover quota."""
    if not due:
        typer.echo("Pass --due (or use snapshot / incremental / backfill / refresh / fanout for one dataset).")
        raise typer.Exit(EXIT_USAGE)
    state = _state(ctx)
    today = utcnow().date()
    if dry_run:
        jobs = plan_due(state.registry, state.output, today)
        _table([j.__dict__ | {"phase": j.phase} for j in jobs], ["dataset", "mode", "reason", "phase"])
        return
    gateway = state.gateway(budget=budget)
    api_version = None
    try:
        info = gateway.version()
        api_version = str(info.get("version") or info)
    except QuotaExhausted as exc:
        typer.echo(f"Paused before starting: {exc.reason}")
        raise typer.Exit(EXIT_PAUSED) from exc
    except Exception as exc:  # noqa: BLE001
        log.warning("could not read API version: %s", exc)
    runner = state.runner(gateway, api_version=api_version)
    result = run_due(runner, state.registry, state.output, today, state.settings.daily_reserve_pct)
    rows = [
        {
            "dataset": m.dataset,
            "mode": m.mode,
            "status": m.status,
            "rows": m.data["rows"],
            "requests": m.data["requests"],
        }
        for m in result.ran
    ]
    _table(rows, ["dataset", "mode", "status", "rows", "requests"])
    for job, why in result.skipped:
        typer.echo(f"skipped {job.dataset} {job.mode}: {why}")
    for job, why in result.failed or []:
        typer.echo(f"FAILED {job.dataset} {job.mode}: {why}")
    typer.echo(f"\nRequests used: {gateway.requests}; daily quota left: {gateway.limiter.daily_remaining}")
    if result.failed:
        notify(state.settings.alert_webhook, f"tango-ingest run --due: {len(result.failed)} dataset(s) failed")
        raise typer.Exit(EXIT_FAILED)
    if result.paused:
        typer.echo(f"Paused at {result.paused.dataset} {result.paused.mode}; the next run resumes it.")
        notify(state.settings.alert_webhook, "tango-ingest run --due paused: daily quota reached")
        raise typer.Exit(EXIT_PAUSED)


@app.command()
def snapshot(
    ctx: typer.Context, name: str, fresh: FreshOpt = False, force: ForceOpt = False, budget: BudgetOpt = None
) -> None:
    """Pull a whole dataset."""
    raise typer.Exit(_run_one(_state(ctx), name, "snapshot", budget, fresh=fresh, force=force))


@app.command()
def incremental(
    ctx: typer.Context,
    name: str,
    since: Annotated[
        str | None, typer.Option("--since", help="Start date YYYY-MM-DD instead of the saved watermark.")
    ] = None,
    fresh: FreshOpt = False,
    force: ForceOpt = False,
    budget: BudgetOpt = None,
) -> None:
    """Pull rows changed or added since the last finished run (minus the lookback days)."""
    start = date.fromisoformat(since) if since else None
    raise typer.Exit(_run_one(_state(ctx), name, "incremental", budget, since=start, fresh=fresh, force=force))


@app.command()
def backfill(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Argument(help="Dataset to backfill.")] = None,
    fy: Annotated[list[int] | None, typer.Option("--fy", help="Only these fiscal years (repeatable).")] = None,
    month: Annotated[list[str] | None, typer.Option("--month", help="Only these months, YYYY-MM.")] = None,
    queue: Annotated[bool, typer.Option("--queue", help="Work through every backfill that is due.")] = False,
    fresh: FreshOpt = False,
    force: ForceOpt = False,
    budget: BudgetOpt = None,
) -> None:
    """Pull every partition of a dataset (fiscal years or months), newest first."""
    state = _state(ctx)
    if queue:
        jobs = [j for j in plan_due(state.registry, state.output, utcnow().date()) if j.mode == "backfill"]
        code = EXIT_OK
        for job in jobs:
            code = _run_one(state, job.dataset, "backfill", budget, force=force)
            if code == EXIT_PAUSED:
                break
        if not jobs:
            typer.echo("No backfills are due.")
        raise typer.Exit(code)
    if not name:
        typer.echo("Name a dataset, or pass --queue.")
        raise typer.Exit(EXIT_USAGE)
    only = [f"fy{y}" for y in fy or []] + list(month or [])
    raise typer.Exit(_run_one(state, name, "backfill", budget, only=only or None, fresh=fresh, force=force))


@app.command()
def refresh(
    ctx: typer.Context, name: str, fresh: FreshOpt = False, force: ForceOpt = False, budget: BudgetOpt = None
) -> None:
    """Re-pull the newest partitions (current and prior fiscal year, or last two months)."""
    raise typer.Exit(_run_one(_state(ctx), name, "refresh", budget, fresh=fresh, force=force))


@app.command()
def fanout(
    ctx: typer.Context, name: str, fresh: FreshOpt = False, force: ForceOpt = False, budget: BudgetOpt = None
) -> None:
    """Call a child endpoint once per key of the parent dataset's latest finished run."""
    raise typer.Exit(_run_one(_state(ctx), name, "fanout", budget, fresh=fresh, force=force))


@app.command()
def status(
    ctx: typer.Context,
    all_: Annotated[bool, typer.Option("--all", help="Include datasets that are off by default.")] = False,
) -> None:
    """Show freshness, last run and quota left for each dataset."""
    state = _state(ctx)
    rows = dataset_status(state.registry, state.output, utcnow().date(), include_disabled=all_)
    for r in rows:
        r["stale"] = "STALE" if r["stale"] else ""
    _table(rows, ["dataset", "last_run", "last_ok", "age_days", "rows", "stale", "quota_left"])


@app.command()
def verify(
    ctx: typer.Context,
    name: str,
    light: Annotated[bool, typer.Option("--light", help="Skip checks that read the data files.")] = False,
) -> None:
    """Re-run data quality checks on a dataset's latest finished run."""
    state = _state(ctx)
    run_ = run_verify(state.output, state.registry.get(name), light=light)
    if run_ is None:
        typer.echo(f"{name}: no finished run to check")
        raise typer.Exit(EXIT_USAGE)
    for check, result in run_.data["checks"].items():
        ok = result.get("ok") if isinstance(result, dict) else None
        typer.echo(f"{check}: {'ok' if ok else 'not ok' if ok is False else 'info'}")
    typer.echo(f"{name} run {run_.run_id}: {run_.status}")
    raise typer.Exit(EXIT_OK if run_.status in FINISHED else EXIT_FAILED)


@app.command()
def shapes(
    ctx: typer.Context,
    check: Annotated[bool, typer.Option("--check", help="Only report shape files that are out of date.")] = False,
) -> None:
    """Regenerate full shape files from the installed SDK's field schemas."""
    state = _state(ctx)
    if check:
        stale = []
        for ds in state.registry:
            if not ds.sdk_model or not ds.use_shape:
                continue
            path = shape_file(state.settings.config_dir, ds.name)
            current = parse_shape_file(path.read_text()) if path.is_file() else []
            if current != generate_shape(ds.sdk_model, ds.shape_exclude):
                stale.append(ds.name)
        typer.echo("Out of date: " + ", ".join(stale) if stale else "All generated shapes are current.")
        raise typer.Exit(EXIT_FAILED if stale else EXIT_OK)
    for name, count in write_generated_shapes(state.settings.config_dir, state.registry):
        typer.echo(f"{name}: {count} fields")


def main() -> None:
    app()


if __name__ == "__main__":
    main()

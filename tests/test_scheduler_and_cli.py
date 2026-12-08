from __future__ import annotations

from datetime import timedelta

from typer.testing import CliRunner

from tango_ingest.cli import app
from tango_ingest.limiter import Limiter
from tango_ingest.manifest import list_runs
from tango_ingest.scheduler import plan_due, run_due

from .conftest import TODAY


def test_plan_starts_with_initial_loads(env):
    jobs = {(j.dataset, j.mode): j.reason for j in plan_due(env.registry, env.output, TODAY)}
    assert jobs[("things", "snapshot")] == "initial load"
    assert jobs[("cursor_things", "backfill")] == "initial load"
    assert ("thing_children", "fanout") not in jobs  # parent has not finished yet
    assert ("things", "incremental") not in jobs


def test_run_due_runs_regular_jobs_then_backfills_and_fanouts(env):
    runner = env.runner()
    result = run_due(runner, env.registry, env.output, TODAY, reserve_pct=30)
    ran = {(m.dataset, m.mode): m.status for m in result.ran}
    assert ran[("things", "snapshot")] == "complete"
    assert ran[("thing_children", "fanout")] == "complete"  # second pass, after its parent
    assert ran[("cursor_things", "backfill")] == "complete"
    assert ran[("gated", "snapshot")] == "skipped_tier"
    assert not result.failed

    # A week later the daily and weekly jobs are due again; the quarterly backfill is not.
    later = TODAY + timedelta(days=8)
    jobs = {(j.dataset, j.mode) for j in plan_due(env.registry, env.output, later)}
    assert ("things", "incremental") in jobs and ("cursor_things", "refresh") in jobs
    assert ("cursor_things", "backfill") not in jobs


def test_run_due_stops_at_the_quota_and_resumes_next_time(env):
    env.fake.daily_remaining = 6
    result = run_due(env.runner(), env.registry, env.output, TODAY, reserve_pct=30)
    assert result.paused is not None
    env.fake.daily_remaining = 10_000
    jobs = plan_due(env.registry, env.output, TODAY)
    assert any(j.reason == "resume" for j in jobs)


def test_backfill_keeps_a_reserve_for_scheduled_runs():
    limiter = Limiter(per_minute=6000, reserve_pct=30, sleep=lambda s: None)
    from tango import RateLimitInfo

    limiter.observe(RateLimitInfo(daily_limit=1000, daily_remaining=301))
    limiter.acquire()  # 301 > reserve 300
    limiter.observe(RateLimitInfo(daily_limit=1000, daily_remaining=300))
    try:
        limiter.acquire()
    except Exception as exc:  # noqa: BLE001
        assert "reserve 300" in str(exc)
    else:
        raise AssertionError("expected QuotaExhausted")


def test_cli_lists_datasets_and_dry_runs(tmp_path, config_dir, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    base = ["--config-dir", str(config_dir), "--output", str(tmp_path / "out")]
    result = runner.invoke(app, [*base, "datasets"])
    assert result.exit_code == 0, result.output
    assert "cursor_things" in result.output
    result = runner.invoke(app, [*base, "run", "--due", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "initial load" in result.output
    result = runner.invoke(app, [*base, "status"])
    assert result.exit_code == 0 and "never" in result.output


def test_cli_verify_reports_checks(env, config_dir, tmp_path, monkeypatch):
    env.runner().run("things", "snapshot")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app, ["--config-dir", str(config_dir), "--output", env.settings.output, "verify", "things"]
    )
    assert result.exit_code == 0, result.output
    assert "primary_key: ok" in result.output
    assert list_runs(env.output, "things")[-1].status == "complete"

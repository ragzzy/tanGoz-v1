from __future__ import annotations

from datetime import date, timedelta

import pytest

from tango_ingest.limiter import QuotaExhausted
from tango_ingest.manifest import (
    COMPLETE,
    NEEDS_REVIEW,
    PAUSED,
    RUNNING,
    SKIPPED_TIER,
    Locked,
    Manifest,
    iso,
    list_runs,
    utcnow,
)
from tango_ingest.output import Output
from tango_ingest.runner import FilterIgnored, UsageError

from .conftest import TODAY


def test_snapshot_writes_every_row_with_envelope(env):
    manifest = env.runner().run("things", "snapshot")

    assert manifest.status == COMPLETE
    assert manifest.data["rows"] == 250
    # 25 rows a page, a part file every 40 rows -> pages are grouped two at a time (50 rows)
    assert len(manifest.data["files"]) == 5
    rows = env.records(manifest)
    assert [r["record"]["key"] for r in rows] == [f"K{i:04d}" for i in range(250)]
    meta = rows[0]["_meta"]
    assert meta["run_id"] == manifest.run_id and meta["page"] == 1 and "shape" not in meta["params"]
    assert manifest.data["checks"]["completeness"]["ok"] is True
    assert manifest.data["checks"]["primary_key"]["ok"] is True
    # The manifest on disk matches, and file names are deterministic.
    on_disk = Manifest.load(env.output, manifest.rel)
    assert on_disk.data["status"] == COMPLETE
    assert on_disk.data["files"][1]["path"].endswith("part-all-000003.jsonl.gz")
    # The requested shape reached the API.
    assert env.fake.calls[0][1]["shape"] == "key,name,award_date,fiscal_year,recipient(*)"


def test_single_object_endpoint(env):
    manifest = env.runner().run("single", "snapshot")
    assert manifest.status == COMPLETE
    assert env.records(manifest)[0]["record"] == {"states": 50, "updated": "2026-12-01"}


def test_cursor_backfill_partitions_newest_first_with_filter_check(env):
    manifest = env.runner().run("cursor_things", "backfill")

    assert manifest.status == COMPLETE
    assert list(manifest.partitions) == ["fy2027", "fy2026", "fy2025", "fy2024"]
    assert manifest.data["filter_check"] == {"unfiltered_count": 250, "first_partition_count": 0}
    by_fy = {pid: p["rows"] for pid, p in manifest.partitions.items()}
    assert by_fy == {"fy2027": 0, "fy2026": 83, "fy2025": 83, "fy2024": 84}
    assert manifest.data["rows"] == 250
    cursors = [p.get("cursor") for _, p in env.fake.calls if p.get("fiscal_year") == "2025"]
    assert cursors[:4] == [None, "c25", "c50", "c75"]


def test_filter_that_is_ignored_stops_the_backfill(env):
    env.fake.ignore_filters = True
    with pytest.raises(FilterIgnored):
        env.runner().run("cursor_things", "backfill")


def test_month_partitions_cover_each_month_once(env):
    manifest = env.runner().run("monthly_things", "refresh")
    assert list(manifest.partitions) == ["2026-12", "2026-11"]
    assert manifest.partitions["2026-11"]["params"]["posted_after"] == "2026-11-01"
    assert manifest.partitions["2026-11"]["params"]["posted_before"] == "2026-12-01"


def test_daily_quota_pauses_and_the_next_run_resumes_without_duplicates(env):
    env.fake.daily_remaining = 4  # enough for 4 pages, then a daily 429
    with pytest.raises(QuotaExhausted):
        env.runner().run("things", "snapshot")
    paused = list_runs(env.output, "things")[-1]
    assert paused.status == PAUSED
    assert paused.data["rows"] == 100  # 4 pages flushed as two part files

    env.fake.daily_remaining = 1000
    resumed = env.runner().run("things", "snapshot")
    assert resumed.run_id == paused.run_id
    assert resumed.status == COMPLETE
    keys = [r["record"]["key"] for r in env.records(resumed)]
    assert len(keys) == 250 and len(set(keys)) == 250
    resumed_calls = [p.get("page") for path, p in env.fake.calls if path == "/api/things/"]
    assert resumed_calls[4] == "5"  # the resumed walk started at page 5, after the last flushed file


def test_crash_between_flushes_refetches_only_unflushed_pages(env):
    # Page 3 fails: pages 1-2 were flushed (50 rows), so resume starts at page 3.
    gateway = env.gateway()
    runner = env.runner(gateway)
    original = gateway.get_page
    state = {"n": 0}

    def flaky(path, params=None):
        state["n"] += 1
        if state["n"] == 3:
            raise RuntimeError("laptop went to sleep")
        return original(path, params)

    gateway.get_page = flaky
    with pytest.raises(RuntimeError):
        runner.run("things", "snapshot")
    failed = list_runs(env.output, "things")[-1]
    assert failed.data["rows"] == 50
    assert failed.partitions["all"]["next"]["page"] == "3"

    resumed = env.runner().run("things", "snapshot")
    assert resumed.run_id == failed.run_id and resumed.data["rows"] == 250


def test_burst_429_and_5xx_are_retried(env):
    env.fake.failures["/api/things/"] = [
        (429, {"detail": "Rate limit exceeded for burst.", "wait_in_seconds": 7}),
        (502, {"detail": "bad gateway"}),
    ]
    manifest = env.runner().run("things", "snapshot")
    assert manifest.status == COMPLETE and manifest.data["rows"] == 250
    assert 7 in env.sleeps


def test_tier_gate_skips_the_dataset(env):
    manifest = env.runner().run("gated", "snapshot")
    assert manifest.status == SKIPPED_TIER


def test_rejected_expansion_becomes_a_plain_field(env):
    env.fake.reject_expansions = {"recipient"}
    manifest = env.runner().run("things", "snapshot")
    assert manifest.status == COMPLETE
    assert manifest.data["shape"]["current"] == "key,name,award_date,fiscal_year,recipient"
    assert manifest.data["shape"]["changes"] == ["recipient: expansion replaced by plain field"]


def test_rejected_field_is_dropped_and_recorded(env):
    env.fake.reject_fields = {"recipient"}
    manifest = env.runner().run("things", "snapshot")
    assert manifest.status == COMPLETE and manifest.data["rows"] == 250
    assert manifest.data["shape"]["current"] == "key,name,award_date,fiscal_year"
    assert manifest.data["shape"]["changes"][-1] == "recipient: dropped"


def test_incremental_needs_a_watermark_then_uses_it(env):
    with pytest.raises(UsageError):
        env.runner().run("things", "incremental")
    env.runner().run("things", "snapshot")
    later = TODAY + timedelta(days=2)
    manifest = env.runner(today=later).run("things", "incremental")
    window = manifest.data["window"]
    assert window["end"] == later.isoformat()
    # watermark = the snapshot's start date; minus 3 lookback days
    start = date.fromisoformat(window["start"])
    assert start == utcnow().date() - timedelta(days=3)
    assert env.fake.calls[-1][1]["award_date_gte"] == window["start"]


def test_fanout_calls_children_per_parent_key(env):
    env.fake.items = env.fake.items[:6]
    env.runner().run("things", "snapshot")
    manifest = env.runner().run("thing_children", "fanout")
    assert manifest.status == COMPLETE
    rows = env.records(manifest)
    parents = {r["_meta"]["parent_key"] for r in rows}
    assert parents == {"K0000", "K0001", "K0002", "K0004", "K0005"}  # K0003 answered 404
    assert len(rows) == 15
    assert manifest.data["fanout"]["key_count"] == 6


def test_fanout_needs_a_finished_parent(env):
    with pytest.raises(UsageError):
        env.runner().run("thing_children", "fanout")


def test_fresh_heartbeat_locks_the_dataset(env):
    stuck = Manifest.create(env.output, "things", "snapshot")
    stuck.save()
    with pytest.raises(Locked):
        env.runner().run("things", "snapshot")
    # A stale heartbeat is taken over and resumed.
    stuck.data["updated_at"] = iso(utcnow() - timedelta(minutes=30))
    env.output.write_json(stuck.rel, stuck.data)
    assert stuck.status == RUNNING
    manifest = env.runner().run("things", "snapshot")
    assert manifest.run_id == stuck.run_id and manifest.status == COMPLETE


def test_volume_swing_and_deletes_are_flagged(env):
    env.runner().run("things", "snapshot")
    env.fake.items = env.fake.items[:200]
    manifest = env.runner().run("things", "snapshot", fresh=True)
    assert manifest.status == NEEDS_REVIEW
    assert manifest.data["checks"]["volume"]["change_pct"] == -20.0
    deletes = manifest.data["checks"]["deletes"]
    assert deletes["count"] == 50
    assert env.output.read_json(deletes["file"])[0] == "K0200"


def test_s3_style_output_through_fsspec(env, tmp_path):
    env.output = Output("memory://bucket/tango")
    manifest = env.runner().run("things", "snapshot")
    assert manifest.status == COMPLETE
    files = env.output.list("raw/things", suffix=".jsonl.gz")
    assert len(files) == 5
    assert env.output.exists(manifest.rel)
    assert sum(1 for _ in env.output.iter_records(files[0])) == 50


def test_invocation_budget_stops_cleanly(env):
    with pytest.raises(QuotaExhausted):
        env.runner(env.gateway(budget=3)).run("things", "snapshot")
    assert list_runs(env.output, "things")[-1].status == PAUSED


def test_approximate_count_is_reconciled_with_one_exact_call(env):
    env.fake.approximate = True
    manifest = env.runner().run("things", "snapshot")
    part = manifest.partitions["all"]
    assert part["estimated_count"] == 257 and part["count"] == 250 and part["count_type"] == "exact"
    assert manifest.data["checks"]["completeness"]["ok"] is True
    assert env.fake.calls[-1][1] == {"limit": "1", "exact": "true"}


def test_local_disk_check_stops_before_filling_the_disk(env, monkeypatch):
    import shutil as real_shutil

    from tango_ingest import runner as runner_module
    from tango_ingest.runner import DiskFull

    env.runner().run("things", "snapshot")  # learns bytes per row

    class Tiny:
        free = 10

    monkeypatch.setattr(runner_module.shutil, "disk_usage", lambda path: Tiny)
    with pytest.raises(DiskFull):
        env.runner().run("things", "snapshot", fresh=True)
    monkeypatch.setattr(runner_module.shutil, "disk_usage", real_shutil.disk_usage)


def test_retries_and_throttling_are_counted_in_the_manifest(env):
    env.fake.failures["/api/things/"] = [
        (429, {"detail": "Rate limit exceeded for burst.", "wait_in_seconds": 1}),
        (503, {"detail": "unavailable"}),
    ]
    manifest = env.runner().run("things", "snapshot")
    assert manifest.data["http"] == {"retries": 2, "throttled": 1}

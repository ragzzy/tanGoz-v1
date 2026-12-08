"""Runs one dataset in one mode, writing part files and checkpointing in the run manifest."""

from __future__ import annotations

import logging
import shutil
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

import tango
from tango import TangoNotFoundError, TangoValidationError

from . import __version__
from .checks import run_checks
from .client import TangoGateway, TierRequired
from .limiter import QuotaExhausted
from .manifest import (
    FAILED,
    FINISHED,
    PAUSED,
    RUNNING,
    SKIPPED_TIER,
    Manifest,
    check_lock,
    iso,
    latest,
    resumable,
    utcnow,
)
from .output import Output, PartWriter
from .registry import Dataset, Registry
from .settings import Settings
from .shapes import load_shape, repair_shape, shape_version

log = logging.getLogger(__name__)

MAX_SHAPE_REPAIRS = 5


class UsageError(Exception):
    """The request cannot run as asked (wrong mode, no watermark, missing parent)."""


class FilterIgnored(Exception):
    """A partition filter did not narrow the results, so partitioned paging would duplicate data."""


class DiskFull(Exception):
    """The local output folder does not have room for the rest of this partition."""


def bad_shape_paths(error: TangoValidationError) -> list[str]:
    paths = []
    for issue in error.issues:
        path = issue.get("path")
        if isinstance(path, str) and path:
            paths.append(path)
    return paths


class Runner:
    def __init__(
        self,
        settings: Settings,
        registry: Registry,
        output: Output,
        gateway: TangoGateway,
        *,
        today: date | None = None,
        api_version: str | None = None,
    ):
        self.settings = settings
        self.registry = registry
        self.output = output
        self.gateway = gateway
        self.today = today or utcnow().date()
        self.api_version = api_version

    # ------------------------------------------------------------------ public

    def run(
        self,
        name: str,
        mode: str,
        *,
        since: date | None = None,
        only: list[str] | None = None,
        fresh: bool = False,
        force: bool = False,
    ) -> Manifest:
        ds = self.registry.get(name)
        if not ds.supports(mode):
            raise UsageError(f"{name} does not support mode {mode!r}")
        if not force:
            check_lock(self.output, ds.name, self.settings.lock_minutes)

        manifest = None if (fresh or only or since) else resumable(self.output, ds.name, mode)
        if manifest is not None:
            log.info("%s %s: resuming run %s (%s)", ds.name, mode, manifest.run_id, manifest.status)
            manifest.status = RUNNING
        else:
            manifest = self._new_manifest(ds, mode, since=since, only=only)
            log.info("%s %s: starting run %s", ds.name, mode, manifest.run_id)
        self._requests_at_start = self.gateway.requests
        self._requests_before = manifest.data.get("requests", 0)
        self._http_at_start = {"retries": self.gateway.retries, "throttled": self.gateway.throttled}
        self._http_before = dict(manifest.data.get("http") or {"retries": 0, "throttled": 0})
        manifest.save()

        try:
            if mode == "fanout":
                self._run_fanout(ds, manifest)
            else:
                if manifest.data.get("needs_filter_check"):
                    self._check_partition_filter(ds, manifest)
                for pid, part in manifest.partitions.items():
                    if part["status"] != "complete":
                        self._walk(ds, manifest, pid, part)
            self._sync_requests(manifest)
            status = run_checks(self.output, manifest, ds, light=self.settings.light_checks)
            manifest.finish(status)
            log.info(
                "%s %s: %s, %s rows, %s requests",
                ds.name,
                mode,
                status,
                manifest.data["rows"],
                manifest.data["requests"],
            )
            return manifest
        except QuotaExhausted as exc:
            manifest.add_error(f"paused: {exc.reason}")
            self._sync_requests(manifest)
            manifest.finish(PAUSED)
            raise
        except TierRequired as exc:
            manifest.add_error(f"plan tier required: {exc.response_data}")
            self._sync_requests(manifest)
            manifest.finish(SKIPPED_TIER)
            log.warning("%s: skipped, the account's plan does not include it", ds.name)
            return manifest
        except BaseException as exc:
            manifest.add_error(f"{type(exc).__name__}: {exc}")
            self._sync_requests(manifest)
            manifest.finish(FAILED)
            raise

    def watermark(self, ds: Dataset) -> date | None:
        run = latest(
            self.output,
            ds.name,
            modes=("incremental", "snapshot", "backfill", "refresh"),
            statuses=FINISHED,
        )
        return run.watermark() if run else None

    # ------------------------------------------------------------------ setup

    def _new_manifest(self, ds: Dataset, mode: str, *, since: date | None, only: list[str] | None) -> Manifest:
        shape = load_shape(self.settings.config_dir, ds)
        window = None
        if mode == "incremental":
            start = since
            if start is None:
                mark = self.watermark(ds)
                if mark is None:
                    initial = "backfill" if ds.supports("backfill") else "snapshot"
                    raise UsageError(
                        f"{ds.name} has no finished run to start from. Run `tango-ingest {initial} {ds.name}` "
                        "first, or pass --since YYYY-MM-DD."
                    )
                start = mark - timedelta(days=ds.incremental.lookback_days)
            window = (start, self.today)

        base = ds.base_params(self.settings.page_limit)
        if shape:
            base["shape"] = shape

        fields: dict[str, Any] = {
            "tool_version": __version__,
            "sdk_version": tango.__version__,
            "api_version": self.api_version,
            "base_url": self.gateway.base_url,
            "output_root": self.output.root,
            "path": ds.path,
            "key": ds.key,
            "partial": bool(only),
            "shape": {"version": shape_version(shape), "current": shape, "changes": []},
            "window": {"start": window[0].isoformat(), "end": window[1].isoformat()} if window else None,
        }

        if mode == "fanout":
            parent_run, keys = self._parent_keys(ds)
            manifest = Manifest.create(self.output, ds.name, mode, **fields)
            keys_rel = manifest.rel.replace(".json", ".keys.json")
            self.output.write_json(keys_rel, keys)
            manifest.data["fanout"] = {
                "parent": ds.fanout.parent,
                "parent_run_id": parent_run.run_id,
                "keys_file": keys_rel,
                "key_count": len(keys),
                "parent_index": 0,
                "next": None,
            }
            manifest.partitions["all"] = self._partition_state(base)
            return manifest

        parts = ds.partitions(
            mode,
            today=self.today,
            first_fy=self.settings.first_fiscal_year,
            window=window,
            only=only,
        )
        if not parts:
            raise UsageError(f"{ds.name}: no partitions match {only}")
        manifest = Manifest.create(self.output, ds.name, mode, **fields)
        for part in parts:
            manifest.partitions[part.pid] = self._partition_state({**base, **part.params})
        manifest.data["needs_filter_check"] = mode in ("backfill", "refresh") and len(parts) > 1
        return manifest

    @staticmethod
    def _partition_state(params: dict[str, Any]) -> dict[str, Any]:
        return {
            "params": params,
            "next": None,
            "pages": 0,
            "rows": 0,
            "files": 0,
            "count": None,
            "count_type": None,
            "status": "pending",
        }

    def _parent_keys(self, ds: Dataset) -> tuple[Manifest, list[Any]]:
        spec = ds.fanout
        parent_run = latest(self.output, spec.parent, statuses=FINISHED)
        if parent_run is None:
            raise UsageError(f"{ds.name} needs a finished run of {spec.parent} first")
        seen: dict[Any, None] = {}
        for f in parent_run.data["files"]:
            for row in self.output.iter_records(f["path"]):
                value = (row.get("record") or {}).get(spec.parent_key)
                if value is not None:
                    seen.setdefault(value, None)
        return parent_run, list(seen)

    # ------------------------------------------------------------------ partition filter check

    def _check_partition_filter(self, ds: Dataset, manifest: Manifest) -> None:
        """Two cheap calls prove the partition filter narrows results before a long backfill."""
        spec = ds.partition
        filter_keys = {k for k in (spec.param, spec.after, spec.before) if k}
        first = next(iter(manifest.partitions.values()))
        common = {k: v for k, v in first["params"].items() if k not in filter_keys and k != "shape"}
        common["limit"] = 1
        everything = self.gateway.get_page(ds.path, common).count
        narrowed = self.gateway.get_page(
            ds.path, {**common, **{k: v for k, v in first["params"].items() if k in filter_keys}}
        ).count
        manifest.data["filter_check"] = {"unfiltered_count": everything, "first_partition_count": narrowed}
        if everything and narrowed is not None and narrowed >= everything:
            raise FilterIgnored(
                f"{ds.name}: filter {sorted(filter_keys)} did not narrow results "
                f"({narrowed} vs {everything}). The API may not support it; use snapshot instead."
            )
        manifest.data["needs_filter_check"] = False
        self._sync_requests(manifest)
        manifest.save()

    # ------------------------------------------------------------------ walking pages

    def _apply_shape(self, manifest: Manifest, params: dict[str, Any]) -> dict[str, Any]:
        current = manifest.data["shape"].get("current")
        if "shape" in params and current:
            params = {**params, "shape": current}
        return params

    def _fetch(self, ds: Dataset, manifest: Manifest, path: str, params: dict[str, Any]):
        """GET one page, repairing the shape if the API rejects some fields."""
        for _ in range(MAX_SHAPE_REPAIRS + 1):
            params = self._apply_shape(manifest, params)
            try:
                return self.gateway.get_page(path, params), params
            except TangoValidationError as exc:
                bad = bad_shape_paths(exc)
                if "shape" not in params or not bad:
                    raise
                new_shape, changes = repair_shape(params["shape"], bad)
                if not changes or new_shape == params["shape"]:
                    raise
                log.warning("%s: API rejected shape fields %s; %s", ds.name, bad, "; ".join(changes))
                shape = manifest.data["shape"]
                shape["current"] = new_shape
                shape["version"] = shape_version(new_shape)
                shape["changes"].extend(changes)
                manifest.save()
        raise UsageError(f"{ds.name}: shape still rejected after {MAX_SHAPE_REPAIRS} repairs")

    def _meta(self, manifest: Manifest, pid: str, page_no: int, url: str, params: dict[str, Any]) -> dict:
        return {
            "run_id": manifest.run_id,
            "dataset": manifest.dataset,
            "partition": pid,
            "page": page_no,
            "url": url,
            "params": {k: v for k, v in params.items() if k != "shape"},
            "shape_version": manifest.data["shape"].get("version"),
            "fetched_at": iso(utcnow()),
            "sdk_version": tango.__version__,
        }

    def _part_rel(self, manifest: Manifest, pid: str, first_page: int) -> str:
        return f"{manifest.raw_prefix()}/partition={pid}/part-{pid}-{first_page:06d}.jsonl.gz"

    def _walk(self, ds: Dataset, manifest: Manifest, pid: str, part: dict[str, Any]) -> None:
        params = dict(part["next"] or part["params"])
        part["status"] = "running"
        writer: PartWriter | None = None
        pages_in_writer = 0
        try:
            while True:
                page, sent = self._fetch(ds, manifest, ds.path, params)
                if part["count"] is None:
                    part["count"] = page.count
                    part["count_type"] = page.count_type
                    self._check_disk(ds, manifest, part)
                page_no = part["pages"] + pages_in_writer + 1
                if writer is None:
                    writer = self.output.part_writer(self._part_rel(manifest, pid, page_no))
                meta = self._meta(manifest, pid, page_no, page.url, sent)
                for record in page.results:
                    writer.write({"_meta": meta, "record": record})
                pages_in_writer += 1
                if writer.rows >= self.settings.part_rows or page.next_params is None:
                    self._flush(manifest, pid, part, writer, pages_in_writer, page.next_params)
                    writer, pages_in_writer = None, 0
                if page.next_params is None:
                    break
                params = page.next_params
        finally:
            if writer is not None:
                writer.discard()
        if part.get("count_type") == "approximate":
            self._exact_count(ds, part)
        part["status"] = "complete"
        part["next"] = None
        self._sync_requests(manifest)
        manifest.save()

    def _exact_count(self, ds: Dataset, part: dict[str, Any]) -> None:
        """Past 10,000 rows the API estimates counts; one exact=true call reconciles the partition."""
        params = {k: v for k, v in part["params"].items() if k not in ("shape", "page", "cursor")}
        params.update({"limit": 1, "exact": "true"})
        try:
            page = self.gateway.get_page(ds.path, params)
        except TangoValidationError as exc:
            log.warning("%s: exact count not available (%s)", ds.name, exc)
            return
        part["estimated_count"] = part["count"]
        part["count"] = page.count
        part["count_type"] = page.count_type or "exact"

    def _check_disk(self, ds: Dataset, manifest: Manifest, part: dict[str, Any]) -> None:
        """Stop before a local partition fills the disk, using bytes per row seen so far."""
        if not self.output.is_local or not part.get("count"):
            return
        files = list(manifest.data["files"])
        if not files:
            previous = latest(self.output, ds.name, statuses=FINISHED)
            files = previous.data["files"] if previous else []
        rows = sum(f["rows"] for f in files)
        if not rows:
            return
        per_row = sum(f["bytes"] for f in files) / rows
        needed = int((part["count"] - part["rows"]) * per_row * 1.1)
        free = shutil.disk_usage(self.output.base).free
        part["estimated_bytes"] = needed
        if needed > free:
            raise DiskFull(
                f"{ds.name}: about {needed / 1e9:.1f} GB needed for this partition but only "
                f"{free / 1e9:.1f} GB free in {self.output.root}. Free space or set TANGO_OUTPUT to S3."
            )

    def _flush(
        self,
        manifest: Manifest,
        pid: str,
        part: dict[str, Any],
        writer: PartWriter,
        pages: int,
        next_params: dict[str, Any] | None,
    ) -> None:
        if writer.rows:
            written = writer.close()
            first_page = part["pages"] + 1
            manifest.data["files"].append(
                {
                    "path": written.path,
                    "partition": pid,
                    "first_page": first_page,
                    "rows": written.rows,
                    "bytes": written.bytes,
                    "sha256": written.sha256,
                }
            )
            part["rows"] += written.rows
            part["files"] += 1
            manifest.data["rows"] += written.rows
        else:
            writer.discard()
        part["pages"] += pages
        part["next"] = next_params
        self._sync_requests(manifest)
        manifest.save()

    # ------------------------------------------------------------------ fan-out

    def _run_fanout(self, ds: Dataset, manifest: Manifest) -> None:
        state = manifest.data["fanout"]
        part = manifest.partitions["all"]
        keys = self.output.read_json(state["keys_file"])
        base = part["params"]
        part["status"] = "running"
        writer: PartWriter | None = None
        pages_in_writer = 0
        index, params = state["parent_index"], state["next"]
        try:
            while index < len(keys):
                key = keys[index]
                path = ds.fanout.path.format(key=quote(str(key), safe=""))
                try:
                    page, sent = self._fetch(ds, manifest, path, dict(params or base))
                except TangoNotFoundError:
                    log.info("%s: parent %s has no %s (404)", ds.name, key, path)
                    page, sent = None, params or base
                if page is not None:
                    page_no = part["pages"] + pages_in_writer + 1
                    if writer is None:
                        writer = self.output.part_writer(self._part_rel(manifest, "all", page_no))
                    meta = self._meta(manifest, "all", page_no, page.url, sent)
                    meta["parent_key"] = key
                    for record in page.results:
                        writer.write({"_meta": meta, "record": record})
                    pages_in_writer += 1
                params = page.next_params if page is not None else None
                if params is None:
                    index += 1
                if writer is not None and writer.rows >= self.settings.part_rows:
                    state["parent_index"], state["next"] = index, params
                    self._flush(manifest, "all", part, writer, pages_in_writer, None)
                    writer, pages_in_writer = None, 0
            if writer is not None:
                state["parent_index"], state["next"] = index, None
                self._flush(manifest, "all", part, writer, pages_in_writer, None)
                writer = None
        finally:
            if writer is not None:
                writer.discard()
        state["parent_index"], state["next"] = len(keys), None
        part["status"] = "complete"
        self._sync_requests(manifest)
        manifest.save()

    # ------------------------------------------------------------------ bookkeeping

    def _sync_requests(self, manifest: Manifest) -> None:
        manifest.data["requests"] = self._requests_before + (self.gateway.requests - self._requests_at_start)
        stats = manifest.data.setdefault("http", {"retries": 0, "throttled": 0})
        stats["retries"] = self._http_before["retries"] + self.gateway.retries - self._http_at_start["retries"]
        stats["throttled"] = self._http_before["throttled"] + self.gateway.throttled - self._http_at_start["throttled"]
        if self.gateway.limiter.info:
            info = self.gateway.limiter.info
            manifest.data["quota"] = {
                "daily_limit": info.daily_limit,
                "daily_remaining": info.daily_remaining,
                "burst_limit": info.burst_limit,
            }

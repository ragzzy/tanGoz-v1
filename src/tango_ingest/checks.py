"""Data quality checks run at the end of every run and on demand with `tango-ingest verify`."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .manifest import COMPLETE, FAILED_CHECK, FINISHED, NEEDS_REVIEW, Manifest, list_runs
from .shapes import split_top_level

if TYPE_CHECKING:
    from .output import Output
    from .registry import Dataset

log = logging.getLogger(__name__)

VOLUME_TOLERANCE = 0.10
EXAMPLES = 20


def _count_ok(rows: int, count: int, count_type: str) -> bool:
    if count_type == "approximate":
        return True  # an estimate; reconcile with `tango-ingest census --exact`
    # Live data can change by a record or two during a long walk.
    return abs(rows - count) <= max(2, round(count * 0.001))


def _requested_fields(manifest: Manifest) -> set[str]:
    shape = (manifest.data.get("shape") or {}).get("current")
    if not shape:
        return set()
    return {item.split("(", 1)[0].strip() for item in split_top_level(shape)}


def _previous(output: Output, manifest: Manifest, mode: str) -> Manifest | None:
    """The finished run of this mode that finished before this one (this one may still be open)."""
    mine = manifest.data.get("finished_at")
    earlier = [
        r
        for r in list_runs(output, manifest.dataset)
        if r.mode == mode
        and r.status in FINISHED
        and r.run_id != manifest.run_id
        and r.data.get("finished_at")
        and (mine is None or r.data["finished_at"] <= mine)
    ]
    return max(earlier, key=lambda r: r.data["finished_at"]) if earlier else None


def _keys(output: Output, manifest: Manifest, key: str) -> set[Any]:
    found: set[Any] = set()
    for f in manifest.data["files"]:
        for row in output.iter_records(f["path"]):
            value = (row.get("record") or {}).get(key)
            if value is not None:
                found.add(value)
    return found


def run_checks(output: Output, manifest: Manifest, ds: Dataset, *, light: bool = False) -> str:
    """Record checks in the manifest and return the run's final status."""
    checks: dict[str, Any] = {}
    status = COMPLETE

    # Completeness: rows written against the API's count, per partition.
    completeness = {}
    for pid, part in manifest.partitions.items():
        if part.get("count") is None or manifest.mode == "fanout":
            continue
        ctype = part.get("count_type") or "exact"
        ok = _count_ok(part["rows"], part["count"], ctype)
        completeness[pid] = {"rows": part["rows"], "count": part["count"], "count_type": ctype, "ok": ok}
        if not ok:
            status = FAILED_CHECK
    checks["completeness"] = {"ok": all(v["ok"] for v in completeness.values()), "partitions": completeness}

    # Volume: a snapshot should not swing more than 10% from the previous one.
    if manifest.mode == "snapshot":
        prev = _previous(output, manifest, "snapshot")
        if prev and prev.data["rows"]:
            change = (manifest.data["rows"] - prev.data["rows"]) / prev.data["rows"]
            ok = abs(change) <= VOLUME_TOLERANCE
            checks["volume"] = {"ok": ok, "previous_run": prev.run_id, "change_pct": round(change * 100, 2)}
            if not ok and status == COMPLETE:
                status = NEEDS_REVIEW

    if not light and manifest.data["files"]:
        requested = _requested_fields(manifest)
        seen_fields: set[str] = set()
        nulls, duplicates, dup_examples = 0, 0, []
        per_partition: dict[str, set[Any]] = {}
        for f in manifest.data["files"]:
            keys = per_partition.setdefault(f["partition"], set())
            for row in output.iter_records(f["path"]):
                record = row.get("record") or {}
                if isinstance(record, dict):
                    seen_fields.update(record)
                if not ds.key or manifest.mode == "fanout":
                    continue
                value = record.get(ds.key) if isinstance(record, dict) else None
                if value is None:
                    nulls += 1
                elif value in keys:
                    duplicates += 1
                    if len(dup_examples) < EXAMPLES:
                        dup_examples.append(value)
                else:
                    keys.add(value)
        if ds.key and manifest.mode != "fanout":
            checks["primary_key"] = {
                "key": ds.key,
                "ok": nulls == 0 and duplicates == 0,
                "null_keys": nulls,
                "duplicate_keys": duplicates,
                "duplicate_examples": dup_examples,
            }
        if requested:
            checks["schema_drift"] = {
                "ok": not (requested - seen_fields),
                "requested_not_returned": sorted(requested - seen_fields),
                "returned_not_requested": sorted(seen_fields - requested),
            }

        # Deletes: keys in the previous snapshot that this snapshot no longer has.
        if manifest.mode == "snapshot" and ds.key:
            prev = _previous(output, manifest, "snapshot")
            if prev:
                current = set().union(*per_partition.values()) if per_partition else set()
                deleted = sorted(_keys(output, prev, ds.key) - current, key=str)
                checks["deletes"] = {"previous_run": prev.run_id, "count": len(deleted)}
                if deleted:
                    rel = manifest.rel.replace(".json", ".deleted.json")
                    output.write_json(rel, deleted)
                    checks["deletes"]["file"] = rel

    manifest.data["checks"] = checks
    for name, result in checks.items():
        if isinstance(result, dict) and result.get("ok") is False:
            log.warning("%s: check %s did not pass: %s", manifest.dataset, name, result)
    return status


def verify(output: Output, ds: Dataset, *, light: bool = False) -> Manifest | None:
    """Re-run checks on the newest finished (or failed-check) run of a dataset."""
    runs = [r for r in list_runs(output, ds.name) if r.status in FINISHED | {FAILED_CHECK}]
    if not runs:
        return None
    run = runs[-1]
    run.data["status"] = run_checks(output, run, ds, light=light)
    run.save()
    return run

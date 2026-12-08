"""`tango-ingest status`: freshness, last run and quota per dataset, read from the manifests."""

from __future__ import annotations

from datetime import date
from typing import Any

from .manifest import FINISHED, list_runs
from .output import Output
from .registry import Registry, cadence_days


def dataset_status(registry: Registry, output: Output, today: date, include_disabled: bool = False):
    rows: list[dict[str, Any]] = []
    for ds in registry:
        if not ds.enabled and not include_disabled:
            continue
        runs = list_runs(output, ds.name)
        last = runs[-1] if runs else None
        finished = [r for r in runs if r.status in FINISHED]
        last_ok = finished[-1] if finished else None
        age = (today - last_ok.started().date()).days if last_ok else None
        shortest = min((cadence_days(c) for c in ds.schedule.values()), default=None)
        stale = age is None or (shortest is not None and age > 2 * shortest)
        rows.append(
            {
                "dataset": ds.name,
                "enabled": ds.enabled,
                "schedule": ", ".join(f"{m}:{c}" for m, c in ds.schedule.items()),
                "last_run": f"{last.mode} {last.status}" if last else "never",
                "last_ok": last_ok.data["started_at"][:10] if last_ok else "-",
                "age_days": age,
                "rows": last_ok.data["rows"] if last_ok else 0,
                "stale": stale,
                "quota_left": (last.data.get("quota") or {}).get("daily_remaining") if last else None,
            }
        )
    return rows

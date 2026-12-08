"""`tango-ingest census`: one cheap call per dataset to size the backfill and the request budget."""

from __future__ import annotations

import logging
import math
from typing import Any

from tango import TangoAPIError, TangoNotFoundError

from .client import TangoGateway, TierRequired
from .manifest import iso, utcnow
from .output import Output
from .registry import Dataset

log = logging.getLogger(__name__)


def census(
    gateway: TangoGateway,
    datasets: list[Dataset],
    output: Output,
    *,
    exact: bool = False,
    page_limit: int = 100,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for ds in datasets:
        row: dict[str, Any] = {"dataset": ds.name, "group": ds.group, "path": ds.path}
        if ds.fanout:
            row["note"] = f"one call per {ds.fanout.parent} {ds.fanout.parent_key}"
            rows.append(row)
            continue
        params: dict[str, Any] = dict(ds.extra_params)
        if ds.paging in ("page", "cursor"):
            params["limit"] = 1
        if exact:
            params["exact"] = "true"
        try:
            page = gateway.get_page(ds.path, params)
            row["count"] = page.count
            row["count_type"] = page.count_type
            if page.count is not None:
                row["requests_for_full_pull"] = max(1, math.ceil(page.count / page_limit))
        except TierRequired:
            row["note"] = "plan tier required"
        except TangoNotFoundError:
            row["note"] = "endpoint not found"
        except TangoAPIError as exc:
            row["note"] = f"error: {exc}"
        rows.append(row)

    total = sum(r.get("requests_for_full_pull", 0) for r in rows)
    report = {
        "taken_at": iso(utcnow()),
        "exact": exact,
        "datasets": rows,
        "total_requests_for_full_pull": total,
        "requests_used": gateway.requests,
        "daily_limit": gateway.limiter.daily_limit,
        "daily_remaining": gateway.limiter.daily_remaining,
    }
    if gateway.limiter.daily_limit:
        report["days_at_full_quota"] = round(total / gateway.limiter.daily_limit, 1)
    output.write_json(f"_census/census-{utcnow():%Y%m%dT%H%M%SZ}.json", report)
    return report

"""A small fake Tango API behind httpx.MockTransport, plus fixtures to drive the runner."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
import yaml

from tango_ingest.client import TangoGateway
from tango_ingest.limiter import Limiter
from tango_ingest.output import Output
from tango_ingest.registry import Registry
from tango_ingest.runner import Runner
from tango_ingest.settings import Settings

BASE = "https://fake.tango.test"
TODAY = date(2026, 12, 7)


def make_items(n: int) -> list[dict[str, Any]]:
    start = date(2023, 10, 1)
    return [
        {
            "key": f"K{i:04d}",
            "uuid": f"U{i:04d}",
            "fiscal_year": 2024 + (i % 3),
            "award_date": (start + timedelta(days=i * 3)).isoformat(),
            "name": f"Item {i}",
            "recipient": {"uei": f"UEI{i % 7}"},
        }
        for i in range(n)
    ]


@dataclass
class FakeTango:
    items: list[dict[str, Any]] = field(default_factory=lambda: make_items(250))
    daily_remaining: int = 10_000
    daily_limit: int = 25_000
    reject_fields: set[str] = field(default_factory=set)
    reject_expansions: set[str] = field(default_factory=set)
    ignore_filters: bool = False
    approximate: bool = False  # estimate counts unless exact=true, like large Tango lists
    failures: dict[str, list[tuple[int, dict]]] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    # ------------------------------------------------------------------ helpers

    def headers(self) -> dict[str, str]:
        return {
            "X-RateLimit-Daily-Limit": str(self.daily_limit),
            "X-RateLimit-Daily-Remaining": str(self.daily_remaining),
            "X-RateLimit-Daily-Reset": "3600",
            "X-RateLimit-Burst-Limit": "100",
            "X-RateLimit-Burst-Remaining": "99",
            "X-RateLimit-Burst-Reset": "30",
        }

    def json(self, status: int, body: Any, extra: dict[str, str] | None = None) -> httpx.Response:
        return httpx.Response(status, json=body, headers={**self.headers(), **(extra or {})})

    def filtered(self, params: dict[str, str]) -> list[dict[str, Any]]:
        rows = self.items
        if self.ignore_filters:
            return rows
        if "fiscal_year" in params:
            rows = [r for r in rows if r["fiscal_year"] == int(params["fiscal_year"])]
        if "award_date_gte" in params:
            rows = [r for r in rows if r["award_date"] >= params["award_date_gte"]]
        if "posted_after" in params:
            rows = [r for r in rows if r["award_date"] >= params["posted_after"]]
        if "posted_before" in params:
            rows = [r for r in rows if r["award_date"] < params["posted_before"]]
        return rows

    def shaped(self, row: dict[str, Any], shape: str | None) -> dict[str, Any]:
        if not shape:
            return dict(row)
        names = [p.split("(", 1)[0] for p in shape.split(",")]
        return {n: row.get(n) for n in names}

    def list_response(self, path: str, params: dict[str, str], rows: list[dict[str, Any]], cursor: bool):
        limit = int(params.get("limit", 25))
        offset = int(params.get("cursor", "c0")[1:]) if cursor else (int(params.get("page", 1)) - 1) * limit
        chunk = rows[offset : offset + limit]
        nxt = None
        if offset + limit < len(rows):
            q = dict(params)
            if cursor:
                q["cursor"] = f"c{offset + limit}"
            else:
                q["page"] = str(int(params.get("page", 1)) + 1)
            nxt = f"{BASE}{path}?{urlencode(q)}"
        estimate = self.approximate and params.get("exact") != "true"
        body = {
            "count": len(rows) + 7 if estimate else len(rows),
            "next": nxt,
            "previous": None,
            "results": [self.shaped(r, params.get("shape")) for r in chunk],
        }
        return self.json(200, body, {"X-Results-CountType": "approximate" if estimate else "exact"})

    # ------------------------------------------------------------------ transport

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        self.calls.append((path, params))
        queue = self.failures.get(path)
        if queue:
            status, body = queue.pop(0)
            return self.json(status, body)
        if self.daily_remaining <= 0:
            return self.json(
                429, {"detail": "Rate limit exceeded for daily. Try again in 5 hours.", "wait_in_seconds": 18000}
            )
        self.daily_remaining -= 1
        shape = params.get("shape")
        if shape:
            bad = [
                p.split("(", 1)[0]
                for p in shape.split(",")
                if p.split("(", 1)[0] in self.reject_fields
                or ("(" in p and p.split("(", 1)[0] in self.reject_expansions)
            ]
            if bad:
                return self.json(
                    400, {"detail": "Invalid shape", "issues": [{"path": b, "reason": "unknown_field"} for b in bad]}
                )
        if path == "/api/version/":
            return self.json(200, {"version": "9.9.9"})
        if path == "/api/things/":
            return self.list_response(path, params, self.filtered(params), cursor=False)
        if path == "/api/cursor-things/":
            return self.list_response(path, params, self.filtered(params), cursor=True)
        if path == "/api/single/":
            return self.json(200, {"states": 50, "updated": "2026-12-01"})
        if path == "/api/gated/":
            return self.json(403, {"error": "Upgrade required", "code": "tier_required", "required_tier": "medium"})
        if path.startswith("/api/things/") and path.endswith("/children/"):
            key = path.split("/")[3]
            if key == "K0003":
                return self.json(404, {"detail": "Not found."})
            kids = [{"child": f"{key}-{n}", "parent": key} for n in range(3)]
            return self.list_response(path, params, kids, cursor=False)
        return self.json(404, {"detail": "Not found."})


REGISTRY = {
    "datasets": {
        "things": {
            "group": "test",
            "path": "/api/things/",
            "key": "key",
            "incremental": {"params": ["award_date_gte"], "lookback_days": 3},
            "schedule": {"snapshot": "weekly", "incremental": "daily"},
            "priority": 10,
        },
        "cursor_things": {
            "group": "test",
            "path": "/api/cursor-things/",
            "key": "key",
            "paging": "cursor",
            "partition": {"kind": "fiscal_year", "param": "fiscal_year", "first_fy": 2024},
            "incremental": {"params": ["award_date_gte"], "lookback_days": 14},
            "schedule": {"incremental": "daily", "refresh": "weekly", "backfill": "quarterly"},
            "priority": 20,
        },
        "monthly_things": {
            "group": "test",
            "path": "/api/things/",
            "key": "key",
            "partition": {"kind": "month", "after": "posted_after", "before": "posted_before", "start": "2025-10-01"},
            "schedule": {"refresh": "weekly"},
            "priority": 20,
        },
        "thing_children": {
            "group": "test",
            "path": "/api/things/{key}/children/",
            "key": None,
            "use_shape": False,
            "fanout": {"parent": "things", "parent_key": "key", "path": "/api/things/{key}/children/"},
            "schedule": {"fanout": "weekly"},
            "priority": 30,
        },
        "single": {
            "group": "test",
            "path": "/api/single/",
            "key": None,
            "paging": "single",
            "use_shape": False,
            "schedule": {"snapshot": "daily"},
            "priority": 5,
        },
        "gated": {
            "group": "test",
            "path": "/api/gated/",
            "key": "key",
            "schedule": {"snapshot": "weekly"},
            "priority": 50,
        },
    }
}


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    cfg = tmp_path / "config"
    (cfg / "shapes").mkdir(parents=True)
    (cfg / "endpoints.yaml").write_text(yaml.safe_dump(REGISTRY))
    (cfg / "shapes" / "things.txt").write_text("# test shape\nkey\nname\naward_date\nfiscal_year\nrecipient(*)\n")
    (cfg / "shapes" / "cursor_things.txt").write_text("key,name,award_date,fiscal_year\n")
    (cfg / "shapes" / "monthly_things.txt").write_text("key\naward_date\n")
    return cfg


@pytest.fixture
def fake() -> FakeTango:
    return FakeTango()


@dataclass
class Env:
    settings: Settings
    registry: Registry
    output: Output
    fake: FakeTango
    sleeps: list[float]

    def gateway(self, budget: int | None = None, reserve_pct: int = 0) -> TangoGateway:
        limiter = Limiter(per_minute=6000, budget=budget, reserve_pct=reserve_pct, sleep=self.sleeps.append)
        return TangoGateway(
            "test-key", BASE, limiter, transport=httpx.MockTransport(self.fake), sleep=self.sleeps.append
        )

    def runner(self, gateway: TangoGateway | None = None, today: date = TODAY) -> Runner:
        return Runner(self.settings, self.registry, self.output, gateway or self.gateway(), today=today)

    def records(self, manifest) -> list[dict[str, Any]]:
        rows = []
        for f in manifest.data["files"]:
            rows.extend(self.output.iter_records(f["path"]))
        return rows


@pytest.fixture
def env(tmp_path: Path, config_dir: Path, fake: FakeTango) -> Env:
    settings = Settings(
        api_key="test-key",
        output=str(tmp_path / "out"),
        base_url=BASE,
        config_dir=config_dir,
        log_dir=str(tmp_path / "logs"),
        part_rows=40,
        page_limit=25,
        first_fiscal_year=2024,
    )
    return Env(settings, Registry.load(config_dir), Output(settings.output), fake, [])


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, default=str)

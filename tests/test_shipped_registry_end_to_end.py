"""Drive the real config/endpoints.yaml through `run --due` against a generic fake API."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlencode

import httpx

from tango_ingest.client import TangoGateway
from tango_ingest.limiter import Limiter
from tango_ingest.manifest import FINISHED, list_runs
from tango_ingest.output import Output
from tango_ingest.registry import Registry
from tango_ingest.runner import Runner
from tango_ingest.scheduler import run_due
from tango_ingest.settings import Settings

from .conftest import BASE, TODAY

CONFIG = Path(__file__).resolve().parent.parent / "config"
KEY_FIELDS = [
    "key", "uuid", "uei", "code", "sin", "number", "fh_key", "case_id", "opportunity_id", "notice_id", "id",
    "grant_id", "topic_id", "solicitation_id", "forecast_id", "exclusion_key", "uii", "rfq_id",
]  # fmt: skip
FILTER_HINTS = ("_after", "_before", "_gte", "_lte", "fiscal_year")


def generic_api(request: httpx.Request) -> httpx.Response:
    params = dict(request.url.params)
    path = request.url.path
    headers = {"X-RateLimit-Daily-Limit": "25000", "X-RateLimit-Daily-Remaining": "20000"}
    if path.endswith("/coverage/") or path == "/api/version/":
        return httpx.Response(200, json={"ok": True}, headers=headers)
    filtered = any(k.endswith(FILTER_HINTS) for k in params if k not in ("limit", "shape", "page", "cursor"))
    total = 3 if filtered else 30
    limit = int(params.get("limit", 100))
    page = int(params.get("page", 1))
    tag = hashlib.sha1(f"{path}{sorted((k, v) for k, v in params.items() if k != 'page')}".encode()).hexdigest()[:8]
    rows = [{**{k: f"{tag}-{i}" for k in KEY_FIELDS}, "value": i} for i in range(total)]
    chunk = rows[(page - 1) * limit : page * limit]
    nxt = f"{BASE}{path}?{urlencode({**params, 'page': page + 1})}" if page * limit < total else None
    body = {"count": total, "next": nxt, "results": chunk}
    return httpx.Response(200, json=body, headers={**headers, "X-Results-CountType": "exact"})


def test_every_enabled_dataset_runs_end_to_end(tmp_path):
    settings = Settings(
        api_key="k",
        output=str(tmp_path / "out"),
        base_url=BASE,
        config_dir=CONFIG,
        log_dir=str(tmp_path / "logs"),
        page_limit=10,
        first_fiscal_year=2025,
        light_checks=False,
    )
    registry = Registry.load(CONFIG)
    output = Output(settings.output)
    limiter = Limiter(per_minute=10**6, sleep=lambda s: None)
    gateway = TangoGateway("k", BASE, limiter, transport=httpx.MockTransport(generic_api), sleep=lambda s: None)
    runner = Runner(settings, registry, output, gateway, today=TODAY)

    result = run_due(runner, registry, output, TODAY, reserve_pct=30)

    assert not result.failed, result.failed
    assert result.paused is None
    finished = {m.dataset for m in result.ran if m.status in FINISHED}
    enabled = {d.name for d in registry.enabled()}
    assert finished == enabled
    # Every finished run has data files and a manifest saying complete.
    for name in enabled:
        last = list_runs(output, name)[-1]
        assert last.data["files"], name
        assert last.data["checks"]["completeness"]["ok"], name

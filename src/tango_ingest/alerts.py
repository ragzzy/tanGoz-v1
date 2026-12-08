"""Optional alerts: post a short message to a Slack or Teams incoming webhook."""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


def notify(webhook_url: str | None, text: str) -> None:
    if not webhook_url:
        return
    try:
        httpx.post(webhook_url, json={"text": text}, timeout=10.0)
    except httpx.HTTPError as exc:
        log.warning("alert webhook failed: %s", exc)

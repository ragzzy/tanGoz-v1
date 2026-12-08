"""Run manifests: one JSON file per run that is also the checkpoint, heartbeat and watermark.

A manifest is rewritten after every part file is written. It records the next page or cursor
for each partition, so an interrupted run resumes where it stopped, from any machine that can
read the output root.
"""

from __future__ import annotations

import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .output import Output

RUNNING = "running"
PAUSED = "paused_quota"
FAILED = "failed"
SKIPPED_TIER = "skipped_tier"
COMPLETE = "complete"
NEEDS_REVIEW = "needs_review"
FAILED_CHECK = "failed_check"

FINISHED = {COMPLETE, NEEDS_REVIEW}  # usable by readers and as a watermark
RESUMABLE = {RUNNING, PAUSED, FAILED}


class Locked(Exception):
    """Another copy of the tool is working on this dataset right now."""


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def new_run_id(now: datetime | None = None) -> str:
    now = now or utcnow()
    return f"{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


def manifest_rel(dataset: str, run_id: str) -> str:
    return f"_manifests/{dataset}/run_id={run_id}.json"


class Manifest:
    def __init__(self, output: Output, data: dict[str, Any]):
        self.output = output
        self.data = data

    # ------------------------------------------------------------------ creation

    @classmethod
    def create(cls, output: Output, dataset: str, mode: str, **fields: Any) -> Manifest:
        now = utcnow()
        data: dict[str, Any] = {
            "run_id": new_run_id(now),
            "dataset": dataset,
            "mode": mode,
            "status": RUNNING,
            "started_at": iso(now),
            "updated_at": iso(now),
            "finished_at": None,
            "ingest_date": now.date().isoformat(),
            "partitions": {},
            "files": [],
            "rows": 0,
            "requests": 0,
            "errors": [],
            "checks": {},
        }
        data.update(fields)
        return cls(output, data)

    @classmethod
    def load(cls, output: Output, rel: str) -> Manifest:
        return cls(output, output.read_json(rel))

    # ------------------------------------------------------------------ properties

    @property
    def run_id(self) -> str:
        return self.data["run_id"]

    @property
    def dataset(self) -> str:
        return self.data["dataset"]

    @property
    def mode(self) -> str:
        return self.data["mode"]

    @property
    def status(self) -> str:
        return self.data["status"]

    @status.setter
    def status(self, value: str) -> None:
        self.data["status"] = value

    @property
    def rel(self) -> str:
        return manifest_rel(self.dataset, self.run_id)

    @property
    def partitions(self) -> dict[str, dict[str, Any]]:
        return self.data["partitions"]

    def raw_prefix(self) -> str:
        d = self.data
        return f"raw/{d['dataset']}/mode={d['mode']}/ingest_date={d['ingest_date']}/run_id={d['run_id']}"

    def started(self) -> datetime:
        return parse_iso(self.data["started_at"])

    def updated(self) -> datetime:
        return parse_iso(self.data["updated_at"])

    def watermark(self) -> date:
        """The date new data is known to be complete up to."""
        window = self.data.get("window") or {}
        if window.get("end"):
            return date.fromisoformat(window["end"])
        return self.started().date()

    # ------------------------------------------------------------------ persistence

    def save(self) -> None:
        self.data["updated_at"] = iso(utcnow())
        self.output.write_json(self.rel, self.data)

    def finish(self, status: str) -> None:
        self.status = status
        self.data["finished_at"] = iso(utcnow())
        self.save()

    def add_error(self, message: str) -> None:
        self.data["errors"].append({"at": iso(utcnow()), "message": message[:2000]})


# ---------------------------------------------------------------------- queries


def list_runs(output: Output, dataset: str) -> list[Manifest]:
    runs = []
    for rel in output.list(f"_manifests/{dataset}", suffix=".json"):
        name = rel.rsplit("/", 1)[-1]
        # run_id=<id>.json only; sidecars such as run_id=<id>.keys.json are skipped.
        if not name.startswith("run_id=") or name.count(".") != 1:
            continue
        try:
            runs.append(Manifest.load(output, rel))
        except (ValueError, OSError):
            continue
    return sorted(runs, key=lambda m: m.data["started_at"])


def latest(
    output: Output,
    dataset: str,
    *,
    modes: tuple[str, ...] | None = None,
    statuses: set[str] | None = None,
) -> Manifest | None:
    for run in reversed(list_runs(output, dataset)):
        if modes and run.mode not in modes:
            continue
        if statuses and run.status not in statuses:
            continue
        return run
    return None


def check_lock(output: Output, dataset: str, lock_minutes: int) -> None:
    """Refuse to start when another run of this dataset has a fresh heartbeat."""
    run = latest(output, dataset, statuses={RUNNING})
    if run and utcnow() - run.updated() < timedelta(minutes=lock_minutes):
        raise Locked(
            f"{dataset}: run {run.run_id} is still running (heartbeat {run.data['updated_at']}). "
            f"Wait {lock_minutes} minutes after it stops, or pass --force."
        )


def resumable(output: Output, dataset: str, mode: str) -> Manifest | None:
    """The newest run of this mode, if it stopped before finishing."""
    run = latest(output, dataset, modes=(mode,))
    if run and run.status in RESUMABLE:
        return run
    return None

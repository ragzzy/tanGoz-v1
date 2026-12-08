"""What `tango-ingest run --due` does: decide which runs are due, then run them within the quota."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

from .limiter import QuotaExhausted
from .manifest import FINISHED, Locked, Manifest, latest, list_runs, resumable
from .output import Output
from .registry import Dataset, Registry, cadence_days

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Job:
    dataset: str
    mode: str
    reason: str

    @property
    def phase(self) -> str:
        """Backfills spend leftover quota; everything else runs first."""
        return "backfill" if self.mode == "backfill" else "regular"


def last_finished(output: Output, ds: Dataset, mode: str) -> Manifest | None:
    for run in reversed(list_runs(output, ds.name)):
        if run.mode == mode and run.status in FINISHED and not run.data.get("partial"):
            return run
    return None


def initial_mode(ds: Dataset) -> str | None:
    if ds.fanout:
        return "fanout"
    if ds.supports("backfill"):
        return "backfill"
    if ds.supports("snapshot"):
        return "snapshot"
    return None


def plan_due(registry: Registry, output: Output, today: date) -> list[Job]:
    jobs: list[Job] = []
    for ds in registry.enabled():
        if ds.fanout and latest(output, ds.fanout.parent, statuses=FINISHED) is None:
            continue  # parent has never finished; nothing to fan out from yet

        # Unfinished runs resume first.
        pending = [m for m in (ds.schedule or {}) if resumable(output, ds.name, m)]
        init = initial_mode(ds)
        if init and init not in pending and resumable(output, ds.name, init):
            pending.append(init)
        jobs.extend(Job(ds.name, m, "resume") for m in pending)

        if latest(output, ds.name, statuses=FINISHED) is None:
            if init and init not in pending:
                jobs.append(Job(ds.name, init, "initial load"))
            continue

        for mode, cadence in ds.schedule.items():
            if mode in pending:
                continue
            last = last_finished(output, ds, mode)
            if last is None:
                if mode == "backfill":
                    continue  # the initial load already covered history
                jobs.append(Job(ds.name, mode, f"first {mode}"))
            elif (today - last.started().date()).days >= cadence_days(cadence):
                jobs.append(Job(ds.name, mode, f"{cadence} schedule"))
    return jobs


@dataclass
class DueResult:
    ran: list[Manifest]
    skipped: list[tuple[Job, str]]
    paused: Job | None = None
    failed: list[tuple[Job, str]] | None = None


def run_due(runner, registry: Registry, output: Output, today: date, reserve_pct: int) -> DueResult:
    result = DueResult(ran=[], skipped=[], failed=[])
    done: set[tuple[str, str]] = set()
    limiter = runner.gateway.limiter

    def execute(job: Job) -> bool:
        """Run one job. Returns False when the quota stops all further work."""
        done.add((job.dataset, job.mode))
        log.info("due: %s %s (%s)", job.dataset, job.mode, job.reason)
        try:
            result.ran.append(runner.run(job.dataset, job.mode))
        except QuotaExhausted as exc:
            log.warning("quota: %s; stopping here, the next run resumes", exc.reason)
            result.paused = job
            return False
        except Locked as exc:
            result.skipped.append((job, str(exc)))
        except Exception as exc:  # noqa: BLE001 - one dataset failing must not stop the others
            log.exception("%s %s failed", job.dataset, job.mode)
            result.failed.append((job, f"{type(exc).__name__}: {exc}"))
        return True

    limiter.reserve_pct = 0
    # Two passes: a fan-out whose parent finishes in pass one becomes due in pass two.
    for _ in range(2):
        for job in plan_due(registry, output, today):
            if job.phase != "regular" or (job.dataset, job.mode) in done:
                continue
            if not execute(job):
                return result

    limiter.reserve_pct = reserve_pct
    for job in plan_due(registry, output, today):
        if job.phase == "backfill" and (job.dataset, job.mode) not in done and not execute(job):
            return result

    # Fan-outs whose parent was first loaded by a backfill above become due now. The reserve
    # exists for scheduled runs like these, so they may use it.
    limiter.reserve_pct = 0
    for job in plan_due(registry, output, today):
        if job.phase == "regular" and (job.dataset, job.mode) not in done and not execute(job):
            return result
    return result

"""The endpoint registry: one entry per Tango dataset, loaded from config/endpoints.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

MODES = ("snapshot", "backfill", "refresh", "incremental", "fanout")
CADENCE_DAYS = {"daily": 1, "weekly": 7, "monthly": 30, "quarterly": 90}
PAGINGS = ("page", "cursor", "single", "list")


@dataclass(frozen=True)
class PartitionSpec:
    kind: str  # "fiscal_year" or "month"
    param: str | None = None  # fiscal_year kind
    after: str | None = None  # month kind
    before: str | None = None  # month kind
    start: str | None = None  # month kind: first month, YYYY-MM-DD
    first_fy: int | None = None  # fiscal_year kind: overrides TANGO_FIRST_FY
    refresh_count: int = 2  # how many newest partitions the refresh mode re-pulls


@dataclass(frozen=True)
class IncrementalSpec:
    params: tuple[str, ...]
    lookback_days: int = 7


@dataclass(frozen=True)
class FanoutSpec:
    parent: str
    parent_key: str
    path: str  # contains {key}


@dataclass(frozen=True)
class Partition:
    """One independently resumable slice of a run."""

    pid: str
    params: dict[str, Any]


@dataclass
class Dataset:
    name: str
    group: str
    path: str
    key: str | None
    paging: str = "page"
    sdk_method: str | None = None
    sdk_model: str | None = None
    shape_exclude: tuple[str, ...] = ()
    use_shape: bool = True
    partition: PartitionSpec | None = None
    incremental: IncrementalSpec | None = None
    fanout: FanoutSpec | None = None
    schedule: dict[str, str] = field(default_factory=dict)
    extra_params: dict[str, Any] = field(default_factory=dict)
    ordering: str | None = None
    enabled: bool = True
    min_tier: str = "free"
    priority: int = 50
    notes: str = ""

    @property
    def modes(self) -> list[str]:
        return list(self.schedule)

    def supports(self, mode: str) -> bool:
        if mode == "backfill" or mode == "refresh":
            return self.partition is not None
        if mode == "incremental":
            return self.incremental is not None
        if mode == "fanout":
            return self.fanout is not None
        return mode == "snapshot" and self.fanout is None

    def base_params(self, page_limit: int) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if self.paging in ("page", "cursor"):
            params["limit"] = page_limit
        if self.ordering:
            params["ordering"] = self.ordering
        params.update(self.extra_params)
        return params

    # ------------------------------------------------------------------ partitions

    def partitions(
        self,
        mode: str,
        *,
        today: date,
        first_fy: int,
        window: tuple[date, date] | None = None,
        only: list[str] | None = None,
    ) -> list[Partition]:
        """Split a run of this dataset into resumable partitions."""
        if mode in ("snapshot", "fanout"):
            return [Partition("all", {})]
        if mode == "incremental":
            if not self.incremental or window is None:
                raise ValueError(f"{self.name} has no incremental filter or window")
            start = window[0].isoformat()
            return [Partition(param, {param: start}) for param in self.incremental.params]
        if not self.partition:
            raise ValueError(f"{self.name} has no partition settings; use snapshot")
        parts = self._all_partitions(today=today, first_fy=first_fy)
        if mode == "refresh":
            parts = parts[: self.partition.refresh_count]
        if only:
            wanted = set(only)
            parts = [p for p in parts if p.pid in wanted]
        return parts

    def _all_partitions(self, *, today: date, first_fy: int) -> list[Partition]:
        """Every partition, newest first."""
        spec = self.partition
        assert spec is not None
        if spec.kind == "fiscal_year":
            current = current_fiscal_year(today)
            start = spec.first_fy or first_fy
            return [Partition(f"fy{fy}", {spec.param: fy}) for fy in range(current, start - 1, -1)]
        if spec.kind == "month":
            first = date.fromisoformat(spec.start or "2010-01-01").replace(day=1)
            months: list[Partition] = []
            cursor = today.replace(day=1)
            while cursor >= first:
                nxt = next_month(cursor)
                # The "before" bound is the first day of the next month. Whether the API treats it as
                # inclusive or not, no day is skipped; a possible one-day overlap is removed by key.
                params = {spec.after: cursor.isoformat(), spec.before: nxt.isoformat()}
                months.append(Partition(cursor.strftime("%Y-%m"), params))
                cursor = previous_month(cursor)
            return months
        raise ValueError(f"Unknown partition kind {spec.kind!r} on {self.name}")


def current_fiscal_year(today: date) -> int:
    """US federal fiscal year: October through September."""
    return today.year + 1 if today.month >= 10 else today.year


def next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def previous_month(d: date) -> date:
    return (d.replace(day=1) - timedelta(days=1)).replace(day=1)


def cadence_days(cadence: str) -> int:
    try:
        return CADENCE_DAYS[cadence]
    except KeyError as exc:
        raise ValueError(f"Unknown schedule cadence {cadence!r}") from exc


# ---------------------------------------------------------------------- loading


def _tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _dataset(name: str, raw: dict[str, Any]) -> Dataset:
    partition = raw.get("partition")
    incremental = raw.get("incremental")
    fanout = raw.get("fanout")
    ds = Dataset(
        name=name,
        group=raw.get("group", "other"),
        path=raw["path"],
        key=raw.get("key"),
        paging=raw.get("paging", "page"),
        sdk_method=raw.get("sdk_method"),
        sdk_model=raw.get("sdk_model"),
        shape_exclude=_tuple(raw.get("shape_exclude")),
        use_shape=raw.get("use_shape", True),
        partition=PartitionSpec(**partition) if partition else None,
        incremental=(
            IncrementalSpec(
                params=_tuple(incremental["params"]),
                lookback_days=incremental.get("lookback_days", 7),
            )
            if incremental
            else None
        ),
        fanout=FanoutSpec(**fanout) if fanout else None,
        schedule=dict(raw.get("schedule") or {}),
        extra_params=dict(raw.get("extra_params") or {}),
        ordering=raw.get("ordering"),
        enabled=raw.get("enabled", True),
        min_tier=raw.get("min_tier", "free"),
        priority=raw.get("priority", 50),
        notes=raw.get("notes", ""),
    )
    if ds.paging not in PAGINGS:
        raise ValueError(f"{name}: paging must be one of {PAGINGS}")
    for mode, cadence in ds.schedule.items():
        if mode not in MODES:
            raise ValueError(f"{name}: unknown mode {mode!r} in schedule")
        cadence_days(cadence)
        if not ds.supports(mode):
            raise ValueError(f"{name}: mode {mode!r} is scheduled but not configured")
    return ds


class Registry:
    def __init__(self, datasets: dict[str, Dataset]):
        self.datasets = datasets

    @classmethod
    def load(cls, config_dir: Path) -> Registry:
        raw = yaml.safe_load((config_dir / "endpoints.yaml").read_text())
        datasets = {name: _dataset(name, body) for name, body in raw["datasets"].items()}
        for ds in datasets.values():
            if ds.fanout and ds.fanout.parent not in datasets:
                raise ValueError(f"{ds.name}: fan-out parent {ds.fanout.parent!r} is not a dataset")
        return cls(datasets)

    def get(self, name: str) -> Dataset:
        try:
            return self.datasets[name]
        except KeyError as exc:
            known = ", ".join(sorted(self.datasets))
            raise KeyError(f"Unknown dataset {name!r}. Known datasets: {known}") from exc

    def enabled(self) -> list[Dataset]:
        return sorted((d for d in self.datasets.values() if d.enabled), key=lambda d: (d.priority, d.name))

    def __iter__(self):
        return iter(sorted(self.datasets.values(), key=lambda d: (d.priority, d.name)))

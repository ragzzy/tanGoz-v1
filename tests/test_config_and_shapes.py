"""The shipped registry and shapes are valid, and shapes match the installed SDK's schemas."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from tango.shapes import ShapeParser

from tango_ingest.registry import Registry, current_fiscal_year
from tango_ingest.shapes import generate_shape, load_shape, parse_shape_file, repair_shape, split_top_level

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"


@pytest.fixture(scope="module")
def registry() -> Registry:
    return Registry.load(CONFIG)


def test_registry_loads_and_every_schedule_is_supported(registry):
    assert len(registry.datasets) >= 45
    for ds in registry:
        assert ds.schedule, ds.name
        for mode in ds.schedule:
            assert ds.supports(mode), (ds.name, mode)


def test_no_webhook_or_post_endpoints(registry):
    paths = [d.path for d in registry]
    assert not [p for p in paths if "webhook" in p or "validate" in p or "resolve" in p]


@pytest.mark.parametrize("name", ["contracts", "idvs", "entities", "notices", "opportunities", "organizations"])
def test_generated_shapes_validate_against_sdk_models(registry, name):
    ds = registry.get(name)
    shape = load_shape(CONFIG, ds)
    spec = ShapeParser().parse(shape)
    ShapeParser().validate(spec, ds.sdk_model)  # raises on an unknown field


def test_shape_files_are_current_with_the_sdk(registry):
    for ds in registry:
        if ds.sdk_model and ds.use_shape:
            on_disk = parse_shape_file((CONFIG / "shapes" / f"{ds.name}.txt").read_text())
            assert on_disk == generate_shape(ds.sdk_model, ds.shape_exclude), ds.name


def test_excluded_fields_stay_out(registry):
    shape = load_shape(CONFIG, registry.get("idvs"))
    names = {p.split("(")[0] for p in split_top_level(shape)}
    assert "awards" not in names and "orders" not in names and "recipient" in names
    assert "full_text" not in load_shape(CONFIG, registry.get("federal_register"))


def test_every_enabled_non_fanout_dataset_has_a_shape_or_opts_out(registry):
    for ds in registry.enabled():
        if ds.fanout or not ds.use_shape:
            continue
        assert load_shape(CONFIG, ds), ds.name


def test_partitions_newest_first(registry):
    ds = registry.get("contracts")
    parts = ds.partitions("backfill", today=date(2026, 12, 7), first_fy=2024)
    assert [p.pid for p in parts] == ["fy2027", "fy2026", "fy2025", "fy2024"]
    assert ds.partitions("refresh", today=date(2026, 12, 7), first_fy=2000)[1].params == {"fiscal_year": 2026}
    assert current_fiscal_year(date(2026, 9, 30)) == 2026 and current_fiscal_year(date(2026, 10, 1)) == 2027


def test_repair_shape():
    assert repair_shape("a,b(*),c", ["b"]) == ("a,b,c", ["b: expansion replaced by plain field"])
    assert repair_shape("a,b,c", ["b"]) == ("a,c", ["b: dropped"])
    assert repair_shape("a,b(x,y),c", ["b.x"]) == ("a,c", ["b: dropped"])
    assert split_top_level("a,b(c,d(e)),f") == ["a", "b(c,d(e))", "f"]

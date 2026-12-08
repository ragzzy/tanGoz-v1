"""Print the field reference section of docs/DATA_MODEL.md from the registry and the SDK schemas.

Usage: python scripts/field_reference.py > /tmp/fields.md
"""

from __future__ import annotations

from pathlib import Path

import tango
from tango.shapes import SchemaRegistry

from tango_ingest.registry import Registry
from tango_ingest.shapes import load_shape, split_top_level

CONFIG = Path(__file__).resolve().parent.parent / "config"


def nested_fields(registry: SchemaRegistry, model: str) -> str:
    schema = registry.get_schema(model)
    return ", ".join(f"`{name}`" for name in sorted(schema)) if schema else ""


def main() -> None:
    reg = Registry.load(CONFIG)
    schemas = SchemaRegistry()
    print(f"Generated from tango-python {tango.__version__} and `config/` by `scripts/field_reference.py`.\n")
    for ds in reg:
        if ds.fanout or not ds.use_shape:
            continue
        shape = load_shape(CONFIG, ds)
        if not shape:
            continue
        items = split_top_level(shape)
        print(
            f"<details><summary><b>{ds.name}</b> &middot; <code>{ds.path}</code> &middot; key <code>{ds.key}</code>"
            f" &middot; {len(items)} fields</summary>\n"
        )
        schema = schemas.get_schema(ds.sdk_model) if ds.sdk_model else {}
        print("| Field | Type | Nested fields |")
        print("| --- | --- | --- |")
        for item in items:
            name = item.split("(", 1)[0]
            fs = schema.get(name)
            if fs is None:
                kind = "object" if "(" in item else "value"
                print(f"| `{name}` | {kind} | |")
                continue
            nested = fs.nested_model
            type_name = getattr(fs.type, "__name__", str(fs.type))
            if nested:
                nested_name = nested if isinstance(nested, str) else nested.__name__
                type_name = f"{'list of ' if fs.is_list else ''}{nested_name}"
                print(f"| `{name}` | {type_name} | {nested_fields(schemas, nested_name)} |")
            else:
                print(f"| `{name}` | {'list of ' if fs.is_list else ''}{type_name} | |")
        if ds.shape_exclude:
            print(f"\nLeft out of the shape: {', '.join(f'`{f}`' for f in ds.shape_exclude)}.")
        print("\n</details>\n")


if __name__ == "__main__":
    main()

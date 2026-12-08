"""Where files go: a local folder by default, or any fsspec URL such as s3://bucket/prefix.

Local writes go to a ``.tmp`` name and are renamed into place, so a crash never leaves a
half-written part file or manifest. Remote writes are staged in a local temp file and uploaded
whole; S3 object writes are all-or-nothing.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import fsspec
from fsspec.implementations.local import LocalFileSystem


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


@dataclass
class WrittenFile:
    path: str
    rows: int
    bytes: int
    sha256: str


class Output:
    def __init__(self, root: str):
        self.root = root
        try:
            self.fs, base = fsspec.core.url_to_fs(root)
        except ImportError as exc:  # s3fs missing
            raise SystemExit(
                f"Output {root!r} needs an optional package: pip install 'tango-ingest[s3]' ({exc})"
            ) from exc
        self.base = base.rstrip("/")
        self.is_local = isinstance(self.fs, LocalFileSystem)
        if self.is_local:
            os.makedirs(self.base, exist_ok=True)

    def __repr__(self) -> str:
        return f"Output({self.root!r})"

    # ------------------------------------------------------------------ paths

    def abs(self, rel: str) -> str:
        return f"{self.base}/{rel.lstrip('/')}"

    def rel(self, absolute: str) -> str:
        absolute = absolute.rstrip("/")
        prefix = self.base + "/"
        if absolute.startswith(prefix):
            return absolute[len(prefix) :]
        # Some filesystems strip a leading slash (memory://) or add the protocol.
        stripped = self.fs._strip_protocol(absolute)
        base = self.fs._strip_protocol(self.base)
        return stripped[len(base) :].lstrip("/") if stripped.startswith(base) else absolute

    def exists(self, rel: str) -> bool:
        return self.fs.exists(self.abs(rel))

    def list(self, prefix: str, suffix: str = "") -> list[str]:
        target = self.abs(prefix)
        if not self.fs.exists(target):
            return []
        found = self.fs.find(target)
        return sorted(self.rel(p) for p in found if p.endswith(suffix) and not p.endswith(".tmp"))

    def delete(self, rel: str) -> None:
        if self.exists(rel):
            self.fs.rm(self.abs(rel))

    # ------------------------------------------------------------------ small files

    def write_bytes(self, rel: str, data: bytes) -> None:
        target = self.abs(rel)
        if self.is_local:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            tmp = f"{target}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        else:
            self.fs.pipe_file(target, data)

    def read_bytes(self, rel: str) -> bytes:
        return self.fs.cat_file(self.abs(rel))

    def write_json(self, rel: str, obj: Any) -> None:
        self.write_bytes(rel, json.dumps(obj, indent=2, sort_keys=True, default=str).encode())

    def read_json(self, rel: str) -> Any:
        return json.loads(self.read_bytes(rel))

    # ------------------------------------------------------------------ part files

    def part_writer(self, rel: str) -> PartWriter:
        return PartWriter(self, rel)

    def iter_records(self, rel: str) -> Iterator[dict[str, Any]]:
        with self.fs.open(self.abs(rel), "rb") as raw, gzip.open(raw, "rt", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)


class PartWriter:
    """Streams JSON Lines into a gzip file, then publishes it in one step."""

    def __init__(self, output: Output, rel: str):
        self.output = output
        self.rel = rel
        self.rows = 0
        target = output.abs(rel)
        if output.is_local:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            self._tmp = f"{target}.tmp"
        else:
            fd, self._tmp = tempfile.mkstemp(suffix=".jsonl.gz.tmp")
            os.close(fd)
        self._raw = open(self._tmp, "wb")  # noqa: SIM115 - closed in close() or discard()
        self._gz = gzip.GzipFile(fileobj=self._raw, mode="wb", mtime=0)
        self._text = io.TextIOWrapper(self._gz, encoding="utf-8", newline="\n")

    def write(self, record: dict[str, Any]) -> None:
        self._text.write(dumps(record))
        self._text.write("\n")
        self.rows += 1

    def close(self) -> WrittenFile:
        self._text.flush()
        self._text.detach()
        self._gz.close()
        self._raw.flush()
        os.fsync(self._raw.fileno())
        self._raw.close()
        digest = hashlib.sha256()
        with open(self._tmp, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        size = os.path.getsize(self._tmp)
        target = self.output.abs(self.rel)
        if self.output.is_local:
            os.replace(self._tmp, target)
        else:
            self.output.fs.put_file(self._tmp, target)
            os.remove(self._tmp)
        return WrittenFile(self.rel, self.rows, size, digest.hexdigest())

    def discard(self) -> None:
        """Drop an unfinished part file; its pages are fetched again on resume."""
        with contextlib.suppress(Exception):
            self._text.detach()
        for handle in (self._gz, self._raw):
            with contextlib.suppress(Exception):
                handle.close()
        if os.path.exists(self._tmp):
            os.remove(self._tmp)

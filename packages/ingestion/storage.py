"""Original files and page images on local disk. File contents never decide where they are stored."""

import hashlib
import os
import re
from pathlib import Path
from uuid import uuid4

from packages.config import ROOT

_SEEDED = "fixtures/synthetic_oem/documents/"
_SAFE = re.compile(r"[A-Za-z0-9_-]+")


class Storage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def save_original(self, tenant_id: str, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self._write(self.root / "originals" / _safe(tenant_id) / digest, data)
        return f"storage:{tenant_id}/{digest}"

    def read_original(self, uri: str) -> bytes:
        if uri.startswith(_SEEDED):
            return (ROOT / _SEEDED / Path(uri).name).read_bytes()
        tenant_id, digest = uri.removeprefix("storage:").split("/")
        return (self.root / "originals" / _safe(tenant_id) / _safe(digest)).read_bytes()

    def save_image(self, tenant_id: str, run_id: str, page: int, png: bytes) -> None:
        self._write(self._image(tenant_id, run_id, page), png)

    def read_image(self, tenant_id: str, run_id: str, page: int) -> bytes | None:
        path = self._image(tenant_id, run_id, page)
        return path.read_bytes() if path.is_file() else None

    def _image(self, tenant_id: str, run_id: str, page: int) -> Path:
        return self.root / "images" / _safe(tenant_id) / _safe(run_id) / f"{int(page)}.png"

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.name}.{uuid4().hex}.part")
        partial.write_bytes(data)
        os.replace(partial, path)  # readers never see a half-written file


def _safe(name: str) -> str:
    if not _SAFE.fullmatch(name):
        raise ValueError(f"unsafe storage name {name!r}")
    return name

"""Zip a delivery package folder for download, with a size limit, and without following links out of the folder."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

from .errors import AutomationError


class PackageTooLarge(AutomationError):
    pass


def zip_directory(root: Path, max_bytes: int = 60 * 1024 * 1024) -> bytes:
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(str(root))
    buf, total = io.BytesIO(), 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if p.is_symlink() or not p.is_file():
                continue                                    # never follow a link out of the package
            rp = p.resolve()
            if root not in rp.parents:
                continue
            total += rp.stat().st_size
            if total > max_bytes:
                raise PackageTooLarge(f"The package is larger than {max_bytes // (1024 * 1024)} MB.")
            z.write(rp, arcname=str(p.relative_to(root)).replace("\\", "/"))
    return buf.getvalue()

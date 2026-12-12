"""Rewrite the FINISHES table and the aluminium default in frontend/viewer-look.js from finishes.py.

    python tools/sync_viewer_finishes.py          # rewrite
    python tools/sync_viewer_finishes.py --check  # exit 1 if the viewer is out of date
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import finishes  # noqa: E402

JS = ROOT / "frontend" / "viewer-look.js"
_BLOCK = re.compile(r"const FINISHES = \[.*?\n\];", re.S)
_ALU = re.compile(r"const ALUMINUM = \{[^}]*\};")


def render(text: str) -> str:
    a = finishes.ALUMINUM
    text, n1 = _BLOCK.subn(lambda _: finishes.viewer_js_block(), text, count=1)
    text, n2 = _ALU.subn(lambda _: f"const ALUMINUM = {{ color: 0x{a.color:06x}, metalness: {a.metalness}, roughness: {a.roughness} }};", text, count=1)
    if not (n1 and n2):
        raise SystemExit("viewer-look.js no longer has the FINISHES / ALUMINUM lines this script rewrites")
    return text


def main() -> int:
    old = JS.read_text(encoding="utf-8")
    new = render(old)
    if "--check" in sys.argv:
        return 0 if new == old else 1
    JS.write_text(new, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

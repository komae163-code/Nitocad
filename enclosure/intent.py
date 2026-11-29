"""
Offline planner route for enclosure requests: "a case for a Raspberry Pi 4 with vents on the lid" becomes part type `enclosure`
with the board and the options that were actually said. Pure Python (regex), used by smart_parser.parse_description after the
circuit-board check.

It routes only when BOTH a case word and a known board are present, so a plain "box 100 x 80 x 50 mm" or "battery enclosure" is
left to the existing planner. Nothing is invented: a board that is not in the library is never guessed.
"""
from __future__ import annotations

import re
from typing import Any

# most specific first: the first match wins
_BOARDS: list[tuple[re.Pattern[str], str]] = [(re.compile(p, re.I), b) for p, b in (
    (r"\b(?:raspberry\s*pi\s*|rpi\s*|pi\s*)5\b", "rpi5"),
    (r"\b(?:raspberry\s*pi\s*|rpi\s*|pi\s*)zero\s*2\s*w?\b", "rpizero2w"),
    (r"\b(?:raspberry\s*pi\s*|rpi\s*|pi\s*)4(?:\s*b)?\b", "rpi4b"),
    (r"\b(?:raspberry\s*pi\s*|rpi\s*|pi\s*)3(?:\s*b\s*\+|\s*b\s*plus|\s*b)?\b", "rpi3bplus"),
    (r"\b(?:raspberry\s*pi\s+)?pico\b", "pico"),
    (r"\barduino\s*uno\s*r4\b|\buno\s*r4\b", "uno-r4"),
    (r"\barduino\s*uno\b|\buno\s*r3\b|\buno\b", "uno-r3"),
    (r"\barduino\s*leonardo\b|\bleonardo\b", "leonardo"),
    (r"\barduino\s*mega\b|\bmega\s*2560\b", "mega2560"),
    (r"\bnano\s*every\b", "nano-every"),
    (r"\barduino\s*nano\b", "nano"),
    (r"\b(?:arduino\s*)?mkr\b", "mkr"),
    (r"\besp32[\s-]*devkit[\s-]*v1\b", "esp32-devkit-v1"),
    (r"\besp32\b", "esp32-devkitc"),
    (r"\bnodemcu\b", "nodemcu-v3"),
    (r"\bxiao\b", "xiao"),
    (r"\bteensy\s*4\.?1\b", "teensy41"),
    (r"\bteensy\s*4\.?0\b", "teensy40"),
    (r"\bblack\s*pill\b|\bblackpill\b", "blackpill"),
    (r"\bfeather\b", "feather"),
    (r"\bd1[\s-]*mini\b|\bwemos\s*d1\b", "d1-mini"),
)]
_CASE = re.compile(r"\b(case|enclosure|housing|shell|casing|cover|box)\b", re.I)
_VENT = re.compile(r"\b(vents?|ventilat\w*|air\s*flow|airflow|cooling\s+(?:slots?|holes?))\b", re.I)
_SNAP = re.compile(r"\b(snap|slip|friction|press[\s-]*fit|no\s+screws?|screwless|tool[\s-]*less)\b", re.I)
_SCREW = re.compile(r"\bscrew(?:ed|s)?(?:[\s-]*(?:down|on))?\s*(?:lid|cover|top)?\b|\bscrew\b", re.I)
_WALL = re.compile(r"(\d+(?:[.,]\d+)?)\s*mm\s*(?:thick\s*)?walls?\b|walls?\s*(?:of|at|=)?\s*(\d+(?:[.,]\d+)?)\s*mm", re.I)


def board_in(text: str) -> str | None:
    for pattern, board in _BOARDS:
        if pattern.search(text):
            return board
    return None


def enclosure_request(text: str) -> dict[str, Any] | None:
    """-> {"part_type": "enclosure", "parameters": {...}} or None when this is not a board-case request."""
    text = text or ""
    if not _CASE.search(text):
        return None
    board = board_in(text)
    if board is None:
        return None
    params: dict[str, Any] = {"board": board}
    if _SNAP.search(text):
        params["lid_style"] = "slip"
    elif _SCREW.search(text):
        params["lid_style"] = "screw"
    if _VENT.search(text):
        walls = ["lid"]
        if re.search(r"\b(sides?|walls?|all\s+around)\b", text, re.I) and re.search(r"\bvent|ventilat|air", text, re.I):
            walls += ["N", "S"]
        params["vent_walls"] = walls
    m = _WALL.search(text)
    if m:
        wall = float((m.group(1) or m.group(2)).replace(",", "."))
        if 1.2 <= wall <= 8:
            params["wall_mm"] = wall
    return {"part_type": "enclosure", "parameters": params, "warnings": []}

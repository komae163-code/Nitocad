"""The board library: dimensions, mounting holes and connector positions of common dev boards (millimetres).

Coordinates are board-local: the board lies in the XY plane, origin at its south-west corner, length along +X,
width along +Y. A port's `edge` is the board edge the connector faces (S: y=0, N: y=width, W: x=0, E: x=length) and
`center` is measured along that edge from the corner with the smaller coordinate. `bottomZ` is the connector's
bottom relative to the PCB TOP surface (negative: it hangs below, like a microSD card).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

EDGES = ("N", "E", "S", "W")


@dataclass(frozen=True)
class Port:
    id: str
    label: str
    edge: str
    center: float
    width: float
    height: float
    bottom_z: float
    default_on: bool


@dataclass(frozen=True)
class Hole:
    x: float
    y: float
    d: float


@dataclass(frozen=True)
class Board:
    id: str
    name: str
    maker: str
    length: float
    width: float
    pcb_thickness: float
    holes: tuple[Hole, ...]
    ports: tuple[Port, ...]
    height_above: float          # tallest component above the PCB top
    height_below: float          # deepest thing below the PCB top (solder, cards, pins)
    notes: str = ""


@lru_cache(maxsize=1)
def _all() -> dict[str, Board]:
    raw = json.loads((Path(__file__).with_name("boards.json")).read_text(encoding="utf-8"))
    boards: dict[str, Board] = {}
    for b in raw:
        boards[b["id"]] = Board(
            id=b["id"], name=b["name"], maker=b["maker"], length=float(b["length"]), width=float(b["width"]),
            pcb_thickness=float(b["pcbThickness"]),
            holes=tuple(Hole(float(h["x"]), float(h["y"]), float(h["d"])) for h in b["holes"]),
            ports=tuple(Port(p["id"], p["label"], p["edge"], float(p["center"]), float(p["width"]), float(p["height"]),
                             float(p["bottomZ"]), bool(p["defaultOn"])) for p in b["ports"]),
            height_above=float(b["heightAbove"]), height_below=float(b["heightBelow"]), notes=b.get("notes", ""),
        )
    return boards


def list_boards() -> list[dict]:
    return [{"id": b.id, "name": b.name, "maker": b.maker, "length_mm": b.length, "width_mm": b.width,
             "ports": [p.id for p in b.ports]} for b in _all().values()]


def get_board(board_id: str | None) -> Board | None:
    if board_id is None:
        return None
    key = str(board_id).strip().lower()
    boards = _all()
    if key in boards:
        return boards[key]
    squashed = {k.replace("-", "").replace("_", "").replace(" ", ""): v for k, v in boards.items()}
    return squashed.get(key.replace("-", "").replace("_", "").replace(" ", ""))

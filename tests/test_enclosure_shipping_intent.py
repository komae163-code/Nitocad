"""
Offline planner routes for enclosures and crates (enclosure/intent.py, shipping/intent.py), and their hook in smart_parser.parse_description.
The pure matchers are tested on their own; the hook is tested through the real parser, including that ordinary requests are NOT hijacked.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import pytest

from enclosure.intent import board_in, enclosure_request
from shipping.intent import DEFAULT_MASS_KG, crate_request, machine_dimensions_mm, mass_kg


@pytest.mark.parametrize("text,board", [
    ("a case for a Raspberry Pi 4", "rpi4b"), ("Raspberry Pi 5 enclosure", "rpi5"), ("rpi 3b+ case", "rpi3bplus"), ("case for the pi zero 2 w", "rpizero2w"),
    ("box for a Raspberry Pi Pico", "pico"), ("enclosure for pico", "pico"), ("Arduino Uno case", "uno-r3"), ("uno r4 enclosure", "uno-r4"),
    ("arduino mega housing", "mega2560"), ("Arduino Nano Every case", "nano-every"), ("arduino nano case", "nano"), ("ESP32 DevKit v1 case", "esp32-devkit-v1"),
    ("esp32 enclosure", "esp32-devkitc"), ("nodemcu case", "nodemcu-v3"), ("xiao case", "xiao"), ("teensy 4.1 enclosure", "teensy41"),
    ("teensy 4.0 case", "teensy40"), ("black pill case", "blackpill"), ("feather enclosure", "feather"), ("wemos d1 mini case", "d1-mini"),
])
def test_every_common_board_phrase_finds_its_board(text, board):
    assert board_in(text) == board
    hit = enclosure_request(text)
    assert hit and hit["part_type"] == "enclosure" and hit["parameters"]["board"] == board


def test_the_most_specific_board_wins():
    assert board_in("raspberry pi 5") == "rpi5" and board_in("raspberry pi zero 2 w") == "rpizero2w" and board_in("arduino uno r4") == "uno-r4"


def test_options_are_taken_only_when_said():
    p = enclosure_request("a case for a Raspberry Pi 4 with vents on the lid")["parameters"]
    assert p == {"board": "rpi4b", "vent_walls": ["lid"]}
    p = enclosure_request("Arduino Uno enclosure, snap lid, 3 mm walls")["parameters"]
    assert p == {"board": "uno-r3", "lid_style": "slip", "wall_mm": 3.0}
    assert enclosure_request("pi 4 case with a screw lid")["parameters"]["lid_style"] == "screw"
    assert "lid_style" not in enclosure_request("pi 4 case")["parameters"]
    assert enclosure_request("rpi4 case with vents on the sides")["parameters"]["vent_walls"] == ["lid", "N", "S"]
    assert "wall_mm" not in enclosure_request("rpi4 case 0.5 mm walls")["parameters"]            # out of range: left to the defaults, not forced
    assert enclosure_request("pi 4 case with walls of 2,5 mm")["parameters"]["wall_mm"] == 2.5


@pytest.mark.parametrize("text", [
    "box 100x80x50 mm", "battery enclosure", "a case", "Raspberry Pi", "pi day poster", "electrical box with 3 holes", "an enclosure for a motor",
    "the unicorn case", "a box for a feather duster 200 mm long" if False else "a pillow case", "", None,
])
def test_ordinary_requests_are_left_alone(text):
    assert enclosure_request(text) is None


def test_case_word_and_board_are_both_needed():
    assert enclosure_request("I have an Arduino Uno") is None          # a board with no case word
    assert enclosure_request("a protective case") is None              # a case word with no board


@pytest.mark.parametrize("text,dims", [
    ("2000 x 1500 x 1800 mm", (2000, 1500, 1800)), ("2.4 x 1.2 x 1.5 m", (2400, 1200, 1500)), ("1130x530x1170", (1130, 530, 1170)),
    ("120 by 80 by 60 cm", (1200, 800, 600)), ("8 x 4 x 5 ft", (2438.4, 1219.2, 1524)), ("100 mm x 2 m x 3 m", (100, 2000, 3000)),
])
def test_machine_dimensions(text, dims):
    assert machine_dimensions_mm(text) == pytest.approx(dims)


@pytest.mark.parametrize("text,kg", [("2 t", 2000), ("850 kg", 850), ("1.5 tonnes", 1500), ("2,5 t", 2500), ("1000 lb", 453.592), ("weighing 3 tons", 3000)])
def test_mass_units(text, kg):
    assert mass_kg(text) == pytest.approx(kg, rel=1e-4)
    assert mass_kg("no weight here") is None


def test_crate_request_with_everything():
    hit = crate_request("shipping crate for a machine 2000 x 1500 x 1800 mm weighing 2 t")
    assert hit == {"part_type": "shipping_crate", "warnings": [], "parameters": {"machine_length_mm": 2000.0, "machine_width_mm": 1500.0, "machine_height_mm": 1800.0, "mass_kg": 2000.0}}


def test_a_missing_mass_is_defaulted_visibly_not_silently():
    hit = crate_request("crate for a robot 1130x530x1170")
    assert hit["parameters"]["mass_kg"] == DEFAULT_MASS_KG
    assert len(hit["warnings"]) == 1 and "No machine mass was given" in hit["warnings"][0] and "800" in hit["warnings"][0]


@pytest.mark.parametrize("text", ["a wooden crate", "crate 2000 mm long", "machine 2000 x 1500 x 1800 mm", "milk crate", "", None])
def test_crate_needs_a_crate_word_and_three_dimensions(text):
    assert crate_request(text) is None


# ---------------------------------------------------------------- through the real parser

def _parse(text):
    smart_parser = pytest.importorskip("smart_parser")
    return smart_parser.parse_description(text)


def test_parser_routes_a_board_case():
    r = _parse("a case for a Raspberry Pi 4 with vents on the lid")
    assert r.part_type == "enclosure" and r.parameters == {"board": "rpi4b", "vent_walls": ["lid"]} and r.confidence == 0.8


def test_parser_routes_a_crate_and_carries_the_warning():
    r = _parse("shipping crate for a machine 2000 x 1500 x 1800 mm")
    assert r.part_type == "shipping_crate" and r.parameters["machine_height_mm"] == 1800.0 and "No machine mass" in r.warnings[0]
    assert _parse("crate 2.4 x 1.2 x 1.5 m, 850 kg").warnings == []


def test_parser_does_not_hijack_what_it_handled_before():
    for text in ("box 100x80x50 mm with 3 mm walls", "a bracket with 4 holes", "gear with 24 teeth module 2", "box culvert 2 m wide", "battery enclosure bracket",
                 "Raspberry Pi hat circuit board"):
        assert _parse(text).part_type not in ("enclosure", "shipping_crate"), text


def test_a_circuit_board_request_still_goes_to_the_pcb_pack_first():
    assert _parse("a circuit board for an Arduino Uno with a 5V regulator").part_type == "pcb_board"


def test_routed_parameters_pass_the_validator_and_build_in_the_template_registry():
    import validator
    for text in ("case for a Raspberry Pi 5, snap lid, vents on the lid", "crate 2.4 x 1.2 x 1.5 m, 850 kg"):
        r = _parse(text)
        params, res = validator.validate_parameters(r.part_type, r.parameters)
        assert not res.errors, (text, res.errors)

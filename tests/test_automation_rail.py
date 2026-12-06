"""RAIL_ANALYZE: every number is checked against a value worked out by hand from the formulas in automation/rail.py."""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import Registry, TaskContext, TaskFailure  # noqa: E402
from automation import rail  # noqa: E402
from automation.builtins import register_builtins  # noqa: E402


def run(params):
    return rail.make_rail_analyze()(TaskContext("e", "t", "u", "RAIL_ANALYZE", params, {}, {}, "r1", 1, lambda: False)).outputs["result"]


def test_curve_speed_follows_the_cant_formula():
    assert rail.curve_speed_kmh(300, 100, 100) == pytest.approx(math.sqrt(200 * 300 / 11.8), rel=1e-9)     # 71.3 km/h
    assert rail.curve_speed_kmh(300, 100, 100, gauge_mm=1000) > rail.curve_speed_kmh(300, 100, 100)          # a narrower gauge needs less cant for the same speed


def test_braking_distance_with_reaction_and_gradient():
    v = 100 / 3.6
    assert rail.braking_distance_m(100, 0.8) == pytest.approx(v * v / 1.6, rel=1e-9)                          # 482.2 m
    assert rail.braking_distance_m(100, 0.8, reaction_s=2) == pytest.approx(2 * v + v * v / 1.6, rel=1e-9)
    assert rail.braking_distance_m(100, 0.8, downhill_gradient=0.02) == pytest.approx(v * v / (2 * (0.8 - 9.81 * 0.02)), rel=1e-9)
    assert rail.braking_distance_m(100, 0.1, downhill_gradient=0.02) is None                                  # it cannot stop on that slope


def test_throw_formulas():
    c, e = rail.throws_mm(300, 14, 3)
    assert c == pytest.approx(14 ** 2 / (8 * 300) * 1000) and e == pytest.approx(3 * 17 / (2 * 300) * 1000)


LINE = {
    "alignment": [{"type": "straight", "length_m": 1000}, {"type": "curve", "length_m": 400, "radius_m": 300, "cant_mm": 100, "cant_deficiency_mm": 100},
                  {"type": "straight", "length_m": 600, "gradient_permille": 20}],
    "vehicle": {"speed_kmh": 60, "service_decel_ms2": 0.8, "length_m": 160, "width_m": 3.0, "bogie_spacing_m": 14, "end_overhang_m": 3, "floor_height_mm": 1100},
    "signals": [{"name": "S1", "position_m": 0}, {"name": "S3", "position_m": 1300}, {"name": "S2", "position_m": 600}],
    "stations": [{"name": "Central", "position_m": 100, "platform_length_m": 200, "platform_height_mm": 920}],
    "structure_gauge": {"half_width_m": 1.7},
}


def test_a_whole_line_gives_numbers_for_every_requirement():
    r = run(LINE)
    assert r["total_length_m"] == 2000 and r["curve_count"] == 1 and r["min_curve_radius_m"] == 300 and r["max_gradient_permille"] == 20
    assert r["min_curve_speed_limit_kmh"] == pytest.approx(71.31, abs=0.01) and r["speed_margin_kmh"] == pytest.approx(11.31, abs=0.01)
    stop = (60 / 3.6) ** 2 / (2 * (0.8 - 9.81 * 0.02))
    assert r["braking_distance_m"] == pytest.approx(stop, abs=0.01) and r["can_stop_on_steepest_grade"] is True
    assert [s["spacing_m"] for s in r["signal_spacings"]] == [600, 700] and r["min_signal_margin_m"] == pytest.approx(600 - stop, abs=0.01)
    assert r["min_platform_margin_m"] == 40 and r["max_platform_step_mm"] == 180
    c, e = rail.throws_mm(300, 14, 3)
    assert r["clearance_margin_mm"] == pytest.approx(1700 - 1500 - max(c, e), abs=0.1)
    assert r["assumed"] == {"reaction_time_s": 0.0}


def test_nothing_is_invented_when_the_data_is_missing():
    r = run({"alignment": [{"type": "straight", "length_m": 500}]})
    assert r["braking_distance_m"] is None and r["min_signal_margin_m"] is None and r["min_platform_margin_m"] is None
    assert r["clearance_margin_mm"] is None and r["min_curve_speed_limit_kmh"] is None and r["curve_count"] == 0


def test_bad_data_is_refused_with_a_plain_reason():
    for bad in ({}, {"alignment": []}, {"alignment": [{"type": "loop", "length_m": 5}]}, {"alignment": [{"type": "curve", "length_m": 100}]},
                {"alignment": [{"type": "curve", "length_m": 100, "radius_m": 5}]}, {"alignment": [{"type": "straight", "length_m": 10}], "signals": [{"name": "S", "position_m": 99}]}):
        with pytest.raises(TaskFailure) as e:
            run(bad)
        assert e.value.code == "BAD_PARAMS"


def test_it_is_registered_and_costs_nothing():
    reg = register_builtins(Registry())
    assert reg.knows("RAIL_ANALYZE") and "RAIL_ANALYZE" not in reg.not_repeatable

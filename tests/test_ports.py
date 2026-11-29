"""Ports: connection points for any part, with no hand-written interfaces. Pure Python."""
import pytest

import ports as P
from coupling import couple_parts
from test_coupling import KNOWN, bbox_of, blender


def couple(parts):
    return couple_parts(parts, bbox_of=bbox_of, known_types=KNOWN)


def pos(out, name):
    return next(p for p in out if p["name"] == name)["position"]


def test_a_port_mate_places_the_same_as_the_face_mate_it_stands_for():
    by_port = blender()
    by_port[1]["mate"] = {"type": "port", "to": "motor_base", "to_port": "top"}
    by_port[2]["mate"] = {"type": "port", "to": "jar", "to_port": "top", "port": "bottom"}
    assert [p["position"] for p in couple(by_port)] == [p["position"] for p in couple(blender())]


def test_the_axis_port_is_a_shared_centre_line():
    parts = blender()
    parts[3]["mate"] = {"type": "port", "to": "jar", "to_port": "axis", "along": "min", "offset": 10}
    assert pos(couple(parts), "blade") == (0.0, 0.0, 130.0)


def test_hung_and_side_ports():
    parts = blender() + [
        {"name": "feet", "part_type": "box", "parameters": {"l": 100, "w": 100, "h": 5},
         "mate": {"type": "port", "to": "motor_base", "to_port": "bottom"}},
        {"name": "label", "part_type": "box", "parameters": {"l": 40, "w": 2, "h": 20},
         "mate": {"type": "port", "to": "motor_base", "to_port": "front", "align": {"x": "center", "z": "center"}}},
    ]
    out = couple(parts)
    assert pos(out, "feet")[2] == -5.0
    assert pos(out, "label")[1] == -91.0               # its back face against the base's front face (y = -90), centred 1 mm out


def test_ports_that_cannot_meet_say_so():
    parts = blender()
    parts[1]["mate"] = {"type": "port", "to": "motor_base", "to_port": "top", "port": "top"}
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert "cannot meet" in str(e.value) and "bottom" in str(e.value)
    parts[1]["mate"] = {"type": "port", "to": "motor_base", "to_port": "roof"}
    with pytest.raises(ValueError) as e:
        couple(parts)
    assert "to_port must be one of" in str(e.value)


def test_every_part_has_the_same_seven_ports():
    ports = P.bbox_ports((-10, 10, -20, 20, 0, 50))
    assert set(ports) == {"top", "bottom", "front", "back", "left", "right", "axis"}
    assert ports["top"]["origin"] == (0.0, 0.0, 50.0) and ports["front"]["normal"] == (0.0, -1.0, 0.0)
    assert ports["axis"]["origin"] == (0.0, 0.0, 25.0)


def test_world_ports_follow_where_the_part_was_put():
    out = couple(blender())
    wp = P.world_ports(out, bbox_of)
    assert wp["jar"]["bottom"]["origin"] == (0.0, 0.0, 120.0)
    assert wp["jar"]["top"]["origin"] == (0.0, 0.0, 320.0)
    assert wp["lid"]["bottom"]["origin"] == wp["jar"]["top"]["origin"]      # mated ports coincide

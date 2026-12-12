"""The exploded-view JSON carries each part's material, for finishes and the assembly panel. No CadQuery needed."""
import explode_mesh


def _out():
    return {"ok": True, "parts": [{"name": "housing", "off": [0, 0, 0]}, {"name": "bolt_1"}, {"name": "ghost"}]}


def test_each_part_gets_its_material_text():
    out = explode_mesh.attach_materials(_out(), [{"name": "housing", "material": "blue painted cast iron"},
                                                 {"name": "bolt_1", "material": "zinc"}, {"name": "other"}])
    by = {p["name"]: p.get("material") for p in out["parts"]}
    assert by == {"housing": "blue painted cast iron", "bolt_1": "zinc", "ghost": None}


def test_missing_or_odd_materials_are_left_out_and_never_raise():
    spec = [{"name": "housing", "material": None}, {"name": "bolt_1", "material": 5}, {"name": "x", "material": "   "}, None, "junk", {"material": "steel"}]
    out = explode_mesh.attach_materials(_out(), spec)
    assert all("material" not in p for p in out["parts"])
    assert explode_mesh.attach_materials({"ok": True}, None) == {"ok": True}
    assert explode_mesh.attach_materials({"ok": True, "parts": None}, spec) == {"ok": True, "parts": None}


def test_a_very_long_material_is_cut():
    out = explode_mesh.attach_materials(_out(), [{"name": "housing", "material": "x" * 500}])
    assert len(out["parts"][0]["material"]) == 120


def test_finish_for_the_material_in_the_viewer_json_matches_the_glb():
    import finishes
    out = explode_mesh.attach_materials(_out(), [{"name": "housing", "material": "blue painted cast iron"}])
    assert finishes.finish_for(out["parts"][0]["material"]).name == "paint_blue"

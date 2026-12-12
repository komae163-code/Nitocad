"""Geometry verification pure-logic tests (no CadQuery required)."""
from __future__ import annotations

from pathlib import Path

from geometry_verify import VerificationReport, verify_geometry


def test_no_inputs_passes_with_warnings():
    report = verify_geometry(solid=None, stl_path=None)
    # No critical checks ran, no errors → passed
    assert report.passed is True
    assert any("No solid" in w for w in report.warnings)
    assert any("No STL" in w for w in report.warnings)


def test_missing_stl_fails():
    report = verify_geometry(solid=None, stl_path="/nonexistent/path.stl")
    assert report.passed is False
    assert report.checks.get("stl_present") is False
    assert any("not found" in e.lower() for e in report.errors)


def test_report_to_dict():
    r = VerificationReport(passed=True, checks={"a": True}, errors=[], warnings=["w"])
    d = r.to_dict()
    assert d["passed"] is True
    assert d["checks"]["a"] is True
    assert d["warnings"] == ["w"]


# ------------------------------------------------------------------------------------------------ meshing is retried
class _Solid:
    def isValid(self):
        return True


_TETRA_V = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
_TETRA_F = [(0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)]


def test_a_solid_that_meshes_closed_at_a_later_setting_passes(monkeypatch):
    import geometry_verify as GV
    calls = []

    def flaky(shape, tol=0.1, ang=0.2):
        calls.append(tol)
        if tol == 0.1:
            raise AttributeError("'NoneType' object has no attribute 'NbNodes'")        # the failure seen on a lofted body
        return _TETRA_V, _TETRA_F
    monkeypatch.setattr(GV, "_kernel_mesher", flaky)
    _c, errors, _m = GV.verify_solids([("skin", _Solid())])
    assert errors == [] and calls == [0.1, 0.05]


def test_a_solid_that_never_meshes_closed_still_fails(monkeypatch):
    import geometry_verify as GV
    monkeypatch.setattr(GV, "_kernel_mesher", lambda shape, tol=0.1, ang=0.2: (_TETRA_V, _TETRA_F[:3]))      # one face missing
    _c, errors, _m = GV.verify_solids([("skin", _Solid())])
    assert len(errors) == 1 and "not a closed solid" in errors[0]
    monkeypatch.setattr(GV, "_kernel_mesher", lambda shape, tol=0.1, ang=0.2: (_ for _ in ()).throw(RuntimeError("boom")))
    assert "could not be checked" in GV.verify_solids([("skin", _Solid())])[1][0]


def test_a_mesher_passed_in_is_used_as_given_with_no_retries():
    import geometry_verify as GV
    seen = []

    def mesher(shape):
        seen.append(1)
        return _TETRA_V, _TETRA_F[:3]
    errors = GV.verify_solids([("skin", _Solid())], mesher=mesher)[1]
    assert errors and len(seen) == 1

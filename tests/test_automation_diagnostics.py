"""
Things that used to fail with a message that did not help:
  * "Extra inputs are not permitted" when a client sent back the planner's own requirements
  * "The AI could not be reached" for every kind of AI failure, including a plain timeout
  * "The gmsh Python module is not installed" when it was installed but a system library was missing
"""
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import automation_api  # noqa: E402
from automation import system_build as SB  # noqa: E402
from automation.registry import TaskContext, TaskFailure  # noqa: E402


# ----------------------------------------------------------------------------------------------- the start request
@pytest.fixture
def client():
    app = FastAPI()

    @app.post("/automation/executions")
    def start(body: automation_api.StartBody):
        return {"requirements": [r.model_dump() for r in body.requirements], "inputs": body.inputs}

    @app.post("/somewhere/else")
    def other(body: automation_api.PlanBody):
        return {"ok": True}

    automation_api.install_validation_hints(app)
    return TestClient(app)


def test_the_planners_own_candidate_mark_is_accepted_and_dropped(client):
    plan_requirements = [{"id": "R1", "text": "width at least 400 mm", "candidate": True}, {"id": "R2", "text": "clearance at least 5 mm", "candidate": True}]
    r = client.post("/automation/executions", json={"template": "assembly_review_v1", "requirements": plan_requirements, "inputs": {"min_clearance_mm": 5}})
    assert r.status_code == 200
    assert r.json()["requirements"] == [{"id": "R1", "text": "width at least 400 mm"}, {"id": "R2", "text": "clearance at least 5 mm"}]     # nothing downstream sees the mark


def test_a_rejected_field_is_named(client):
    r = client.post("/automation/executions", json={"template": "x", "name": "Wheel Build"})
    assert r.status_code == 422
    msg = r.json()["detail"][0]["msg"]
    assert msg.startswith("Extra inputs are not permitted: name") and "Remove it" in msg
    r = client.post("/automation/executions", json={"template": "x", "requirements": [{"id": "R1", "text": "t", "severity": "high"}]})
    assert "requirements.0.severity" in r.json()["detail"][0]["msg"]


def test_other_problems_say_where_and_other_routes_keep_the_default_answer(client):
    r = client.post("/automation/executions", json={"template": "x", "projectRevision": "r" * 80})
    assert r.status_code == 422 and r.json()["detail"][0]["msg"].startswith("projectRevision: ")
    r = client.post("/somewhere/else", json={"goal": "a goal that is long enough", "extra": 1})
    assert r.status_code == 422 and r.json()["detail"][0]["msg"] == "Extra inputs are not permitted"        # not an /automation route: unchanged
    for body in ({"template": "x", "name": "n"}, {"template": "x", "inputs": {"a": object.__name__}, "requirements": [{"id": ""}]}):
        assert "input" not in client.post("/automation/executions", json=body).json()["detail"][0]                  # a large body is never echoed back


# --------------------------------------------------------------------------------------------------------- AI failures
class FakeDB:
    def __init__(self):
        self.refunded, self.jobs = [], {}
    def create_job_reserved(self, *, description, user_id="default"):
        self.jobs["j1"] = {"user_id": user_id, "state": "reserved"}; return "j1"
    def get_job(self, jid): return self.jobs.get(jid)
    def charge_generation(self, who): return "pool"
    def refund_generation(self, who, pool): self.refunded.append((who, pool))
    def transition_job_state(self, jid, state): self.jobs[jid]["state"] = state


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = FakeDB()
    monkeypatch.setitem(sys.modules, "db", db)
    gen = types.SimpleNamespace(output_dir=tmp_path)
    return types.SimpleNamespace(db=db, gen=gen)


def ctx(params):
    return TaskContext("e", "t", "u", "X", params, {}, {}, "r1", 1, lambda: False)


class APITimeoutError(Exception):
    pass


class AuthenticationError(Exception):
    status_code = 401


class Overloaded(Exception):
    status_code = 503


@pytest.mark.parametrize("exc, phrase", [
    (APITimeoutError("Request timed out. key sk-secret-1234"), "took too long"),
    (AuthenticationError("Incorrect API key provided: sk-secret-1234"), "rejected the server's key"),
    (Overloaded("overloaded sk-secret-1234"), "error on its side"),
    (ConnectionError("sk-secret-1234 unreachable"), "could not connect"),
    (RuntimeError("something odd sk-secret-1234"), "RuntimeError"),
])
def test_a_failed_ai_call_says_why_without_copying_the_providers_words(world, exc, phrase):
    def llm(messages):
        raise exc
    with pytest.raises(TaskFailure) as e:
        SB.make_codegen_build(world.gen, llm_for=lambda owner: llm)(ctx({"description": "four wheels on a car, 600 mm diameter"}))
    assert e.value.code == "MODEL_UNAVAILABLE" and phrase in e.value.message and "sk-secret" not in e.value.message
    assert e.value.message.endswith("You were not charged.") and world.db.refunded == [("u", "pool")]


def test_the_reasons_for_the_other_statuses():
    class E(Exception):
        def __init__(self, code): self.status_code = code
    assert "out of balance" in SB.describe_ai_error(E(402))
    assert "model name" in SB.describe_ai_error(E(404))
    assert "limiting requests" in SB.describe_ai_error(E(429))
    assert "rejected" in SB.describe_ai_error(E(403))


def test_code_generation_is_given_more_time_than_the_planner(world, monkeypatch):
    import ai_models
    seen = {}

    def make_llm(spec, st):
        seen["timeouts"] = (st.AI_TIMEOUT_SECONDS, st.DEEPSEEK_TIMEOUT_SECONDS)
        return lambda messages: "x"

    monkeypatch.setattr(ai_models, "find", lambda st, name: types.SimpleNamespace(available=True))
    monkeypatch.setattr(ai_models, "allowed_for_plan", lambda plan, spec: True)
    monkeypatch.setattr(ai_models, "make_llm", make_llm)
    world.db.get_plan = lambda owner: "basic"
    SB._default_llm("u")
    assert seen["timeouts"] == (120.0, 120.0)                                   # the normal settings are 30 s and 20 s


# ---------------------------------------------------------------------------------------------------------------- gmsh
def test_gmsh_not_installed_and_gmsh_unable_to_start_are_told_apart(monkeypatch):
    import fea.mesh as fm
    real = importlib.import_module

    def fake(failure):
        def import_module(name, *a, **k):
            if name == "gmsh":
                raise failure
            return real(name, *a, **k)
        return import_module

    monkeypatch.setattr(fm.importlib, "import_module", fake(ModuleNotFoundError("No module named 'gmsh'")))
    with pytest.raises(fm.IntegrationUnavailable) as e:
        fm._gmsh_module()
    assert str(e.value) == "The gmsh Python module is not installed."
    monkeypatch.setattr(fm.importlib, "import_module", fake(OSError("libGLU.so.1: cannot open shared object file: No such file or directory")))
    with pytest.raises(fm.IntegrationUnavailable) as e:
        fm._gmsh_module()
    assert "installed but cannot start" in str(e.value) and "libGLU.so.1" in str(e.value) and "libglu1-mesa" in str(e.value)


def test_a_gmsh_that_is_listed_but_cannot_load_does_not_count_as_available(monkeypatch):
    import fea.mesh as fm
    real = importlib.import_module
    monkeypatch.setattr(fm.importlib.metadata, "version", lambda name: "4.15.2")

    def broken(name, *a, **k):
        if name == "gmsh":
            raise OSError("libGLU.so.1: cannot open shared object file")
        return real(name, *a, **k)

    monkeypatch.setattr(fm.importlib, "import_module", broken)
    with pytest.raises(fm.IntegrationUnavailable):
        fm.gmsh_version()                                                         # it used to answer 4.15.2 here, and the failure only came when a run started
    monkeypatch.setattr(fm.importlib, "import_module", lambda name, *a, **k: types.SimpleNamespace(__version__="4.15.2") if name == "gmsh" else real(name, *a, **k))
    assert fm.gmsh_version() == "4.15.2"

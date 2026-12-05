"""
Proposals for failed requirements, and the bounded automatic loop. The end-to-end cases run on your real assembly analysis:
lowering the rotor's outer diameter opens the arm-to-rotor clearance (2.0 mm at 300 mm, 3.6 mm at 230 mm, 8.0 mm at 220 mm).
"""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import assembly_templates as AT  # noqa: E402
from automation import DefinitionError, Engine, Registry, Store, TaskFailure, TaskResult, parse_definition  # noqa: E402
from automation import correction  # noqa: E402
from automation.builtins import register_builtins  # noqa: E402
from automation.templates import get_template  # noqa: E402

LEVER = {"id": "rotor_od", "path": "spec.parts.5.parameters.outer_diameter_mm", "default": 300, "min": 200, "max": 300, "step": 20,
         "improves": {"R-CLR": "-"}}


def checks(limit):
    return [{"requirement": "R-OK", "path": "ok", "op": "eq", "value": True},
            {"requirement": "R-CLR", "path": "clearances.min_non_mating_clearance_mm", "op": "ge", "value": limit}]


def definition(levers=(LEVER,)):
    d = get_template("assembly_review_v1")
    d["id"] = "assembly_fix"
    d["levers"] = list(levers)
    return d


REQS = [{"id": "R-OK", "text": "assembly resolves"}, {"id": "R-CLR", "text": "non-mating clearance"}]


def inputs(limit=5.0):
    return {"spec": AT.corner_module(), "sweep": None, "stack_up": None, "load_case": None, "checks": checks(limit)}


@pytest.fixture
def eng(tmp_path):
    e = Engine(Store(str(tmp_path / "c.db")), register_builtins(Registry()), max_workers=3, poll_seconds=0.02)
    e.start()
    yield e
    e.stop()


def settle(eng, eid, states=("waiting", "completed", "failed", "cancelled")):
    end = time.time() + 25
    while time.time() < end:
        ex = eng.store.get_execution("u", eid)
        if ex["status"] in states:
            return ex
        time.sleep(0.03)
    raise AssertionError(eng.store.get_execution("u", eid)["status"])


def follow(eng, eid):
    """The runs of an automatic chain, first to last, waiting for each to be replaced or to stop."""
    chain = [eid]
    while True:
        settle(eng, chain[-1])
        end = time.time() + 15
        while time.time() < end:                       # give the dispatcher time to decide
            ex = eng.store.get_execution("u", chain[-1])
            evs = [e["kind"] for e in eng.store.events("u", chain[-1])]
            if ex["superseded_by"] or any(k.startswith("auto_correct") for k in evs):
                break
            time.sleep(0.03)
        ex = eng.store.get_execution("u", chain[-1])
        if not ex["superseded_by"]:
            return chain
        chain.append(ex["superseded_by"])


# ------------------------------------------------------------------ the proposal rules, no engine
def rows(**status): return [{"id": k, "text": "", "status": v} for k, v in status.items()]
def ev(req, op, want, got): return {"requirement": req, "status": "FAIL", "detail": {"op": op, "expected": want, "measured": got}}


def test_lowering_lever_for_a_clearance_that_is_too_small():
    p = correction.propose({"spec": {"parts": [{}, {}, {}, {}, {}, {"parameters": {}}]}}, [LEVER], rows(**{"R-CLR": "FAIL"}), [ev("R-CLR", "ge", 5.0, 2.0)])
    assert [(c["lever"], c["from"], c["to"]) for c in p["changes"]] == [("rotor_od", 300, 280)] and p["unresolved"] == []
    assert p["inputsPatch"]["spec"]["parts"][5]["parameters"]["outer_diameter_mm"] == 280
    assert "measured 2.0, needs at least 5.0" in p["rationale"] and p["id"]


def test_the_current_value_beats_the_default_and_bounds_hold():
    spec = {"parts": [{}, {}, {}, {}, {}, {"parameters": {"outer_diameter_mm": 210}}]}
    p = correction.propose({"spec": spec}, [LEVER], rows(**{"R-CLR": "FAIL"}), [ev("R-CLR", "ge", 5.0, 2.0)])
    assert p["changes"][0]["to"] == 200                                              # a step of 20 would go to 190: clamped to the minimum
    spec["parts"][5]["parameters"]["outer_diameter_mm"] = 200
    p = correction.propose({"spec": spec}, [LEVER], rows(**{"R-CLR": "FAIL"}), [ev("R-CLR", "ge", 5.0, 2.0)])
    assert p["changes"] == [] and "already at its minimum" in p["unresolved"][0]["reason"] and p["id"] is None


def test_gain_sizes_the_step_from_the_margin():
    lv = {**LEVER, "gain": 0.5, "step": 2}                                            # 0.5 mm of clearance per mm of lever
    p = correction.propose({"spec": {"parts": [{}, {}, {}, {}, {}, {"parameters": {}}]}}, [lv], rows(**{"R-CLR": "FAIL"}), [ev("R-CLR", "ge", 5.0, 2.0)])
    assert p["changes"][0]["from"] - p["changes"][0]["to"] == 8                       # 3.0 mm short, 10 % extra, 0.5 per mm, in steps of 2


def test_margins_for_each_operator():
    assert correction.margin({"op": "le", "expected": 150, "measured": 180}) == 30 and correction.margin({"op": "ge", "expected": 5, "measured": 2}) == 3
    assert correction.margin({"op": "approx", "expected": 10, "measured": 9}) == 1
    assert correction.margin({"op": "eq", "expected": "a", "measured": "b"}) is None and correction.margin({"op": "ge", "expected": 5, "measured": True}) is None


def test_no_lever_conflict_and_non_numeric_are_left_to_a_person():
    spec = {"a": 10}
    up = {"id": "a_up", "path": "a", "min": 0, "max": 100, "step": 5, "improves": {"R1": "+"}}
    down = {"id": "b_dn", "path": "a", "min": 0, "max": 100, "step": 5, "improves": {"R2": "-"}}
    p = correction.propose(spec, [up, down], rows(R1="FAIL", R2="FAIL", R3="FAIL"), [ev("R1", "ge", 5, 1), ev("R2", "ge", 5, 1), ev("R3", "ge", 5, 1)])
    assert p["changes"] == [] and len(p["unresolved"]) == 3
    assert any("No lever is declared" in u["reason"] for u in p["unresolved"]) and any("both ways" in u["reason"] for u in p["unresolved"])
    p = correction.propose({"a": "wide"}, [up], rows(R1="FAIL"), [ev("R1", "ge", 5, 1)])
    assert "no current value" in p["unresolved"][0]["reason"]


def test_two_requirements_helped_by_one_lever_in_one_direction_move_it_once():
    lv = {"id": "t", "path": "t", "min": 1, "max": 20, "step": 2, "improves": {"R1": "+", "R2": "+"}}
    p = correction.propose({"t": 4}, [lv], rows(R1="FAIL", R2="FAIL"), [ev("R1", "ge", 5, 1), ev("R2", "ge", 5, 1)])
    assert len(p["changes"]) == 1 and p["changes"][0]["to"] == 6 and p["changes"][0]["requirements"] == ["R1", "R2"]


def test_set_path_makes_a_copy_and_refuses_missing_parents():
    base = {"a": {"b": [1, {"c": 2}]}}
    out = correction.set_path(base, "a.b.1.c", 9)
    assert out["a"]["b"][1]["c"] == 9 and base["a"]["b"][1]["c"] == 2
    with pytest.raises(KeyError):
        correction.set_path(base, "a.x.y", 1)
    assert correction.get_path(base, "a.b.0") == 1 and correction.get_path(base, "a.q") != 1


def test_next_revision_names():
    assert [correction.next_revision(x) for x in ("r1", "r9", "rev-12", "draft")] == ["r2", "r10", "rev-13", "draft-fix1"]


# ------------------------------------------------------------------ lever definitions
@pytest.mark.parametrize("lever,fragment", [
    ({**LEVER, "min": 300, "max": 200}, "min < max"), ({**LEVER, "step": 0}, "0 < step"), ({**LEVER, "step": 500}, "0 < step"),
    ({**LEVER, "improves": {"R-CLR": "up"}}, "improves"), ({**LEVER, "improves": {}}, "improves"), ({**LEVER, "path": "spec..x"}, "dotted path"),
    ({**LEVER, "path": "../etc"}, "dotted path"), ({**LEVER, "default": 999}, "default"), ({**LEVER, "gain": -1}, "gain"), ({**LEVER, "id": "bad id"}, "id")])
def test_bad_levers_are_refused_with_the_reason(lever, fragment):
    with pytest.raises(DefinitionError) as e:
        parse_definition(definition([lever]), register_builtins(Registry()))
    assert fragment in " | ".join(e.value.messages)


def test_duplicate_lever_ids_refused():
    with pytest.raises(DefinitionError, match="duplicate"):
        parse_definition(definition([LEVER, dict(LEVER)]), register_builtins(Registry()))


# ------------------------------------------------------------------ on the real assembly analysis
def test_a_failed_clearance_gets_a_proposal_that_names_what_re_runs(eng):
    eid = eng.submit("u", definition(), inputs=inputs(5.0), requirements=REQS)
    settle(eng, eid)
    p = eng.propose("u", eid)
    assert p["failed"] == ["R-CLR"] and p["changes"][0]["to"] == 280 and p["suggestedRevision"] == "r2"
    assert [t["id"] for t in p["impact"]["rerun"]] == ["resolve", "measure", "verify", "release_review"] and p["autoApplicable"] is True


def test_applying_a_proposal_runs_the_next_revision_and_refuses_stale_ids(eng):
    eid = eng.submit("u", definition(), inputs=inputs(5.0), requirements=REQS)
    settle(eng, eid)
    eng.store.cancel("u", eid)
    p = eng.propose("u", eid)
    with pytest.raises(DefinitionError, match="out of date"):
        eng.apply_proposal("u", eid, "made-up-id")
    new = eng.apply_proposal("u", eid, p["id"])
    ex = settle(eng, new)
    assert ex["project_revision"] == "r2" and ex["parent_id"] == eid and ex["changed_inputs"] == ["spec"]
    assert [e["detail"]["origin"] for e in eng.store.events("u", new) if e["kind"] == "execution_created"] == ["proposal"]
    assert eng.store.get_execution("u", new)["inputs"]["spec"]["parts"][5]["parameters"]["outer_diameter_mm"] == 280


def test_nothing_to_propose_when_everything_passes(eng):
    eid = eng.submit("u", definition(), inputs=inputs(1.0), requirements=REQS)
    settle(eng, eid)
    p = eng.propose("u", eid)
    assert p["changes"] == [] and p["failed"] == [] and p["id"] is None and p["impact"] is None


def test_automatic_loop_finds_a_passing_design_within_the_levers_and_leaves_the_sign_off_to_a_person(eng):
    eid = eng.submit("u", definition(), inputs=inputs(5.0), requirements=REQS, auto_correct=5)
    chain = follow(eng, eid)
    revs = [eng.store.get_execution("u", x)["project_revision"] for x in chain]
    assert revs == ["r1", "r2", "r3", "r4", "r5"]
    ods = [eng.store.get_execution("u", x)["inputs"]["spec"]["parts"][5]["parameters"].get("outer_diameter_mm") for x in chain]
    assert ods == [None, 280, 260, 240, 220] and all(o is None or 200 <= o <= 300 for o in ods)
    last = settle(eng, chain[-1])
    assert last["status"] == "waiting" and {t["id"]: t["state"] for t in last["tasks"]}["release_review"] == "waiting_approval"     # a person signs off
    assert eng.validation("u", chain[-1])["validated"] is True
    for earlier in chain[:-1]:
        ex = eng.store.get_execution("u", earlier)
        assert ex["status"] == "cancelled" and ex["superseded_by"] and eng.validation("u", earlier)["validated"] is False      # kept, with its evidence
    assert eng.store.count_active("u") == 1
    assert all(not any(e["kind"] == "approval_approved" for e in eng.store.events("u", x)) for x in chain)


def test_the_budget_stops_the_loop(eng):
    eid = eng.submit("u", definition(), inputs=inputs(5.0), requirements=REQS, auto_correct=2)
    chain = follow(eng, eid)
    assert len(chain) == 3
    ex = settle(eng, chain[-1])
    stop = [e for e in eng.store.events("u", chain[-1]) if e["kind"] == "auto_correct_stopped"][0]
    assert "budget" in stop["detail"]["reason"] and ex["status"] == "waiting" and eng.validation("u", chain[-1])["validated"] is False


def test_levers_running_out_of_room_stops_and_says_what_is_left(eng):
    lv = {**LEVER, "min": 260}                                                          # can reach 260 but not the 220 that is needed
    eid = eng.submit("u", definition([lv]), inputs=inputs(5.0), requirements=REQS, auto_correct=5)
    chain = follow(eng, eid)
    assert len(chain) == 3
    stop = [e for e in eng.store.events("u", chain[-1]) if e["kind"] == "auto_correct_stopped"][0]
    assert "no automatic fix" in stop["detail"]["reason"] and "already at its minimum" in stop["detail"]["unresolved"][0]["reason"]


def test_a_requirement_with_no_lever_is_left_to_a_person(eng):
    other = {**LEVER, "improves": {"R-OTHER": "-"}}
    eid = eng.submit("u", definition([other]), inputs=inputs(5.0), requirements=REQS, auto_correct=3)
    assert follow(eng, eid) == [eid]
    stop = [e for e in eng.store.events("u", eid) if e["kind"] == "auto_correct_stopped"][0]
    assert "No lever is declared" in stop["detail"]["unresolved"][0]["reason"] and eng.store.get_execution("u", eid)["status"] == "waiting"


def test_a_passing_run_is_not_touched(eng):
    eid = eng.submit("u", definition(), inputs=inputs(1.0), requirements=REQS, auto_correct=3)
    assert follow(eng, eid) == [eid]
    assert any(e["kind"] == "auto_correct_not_needed" for e in eng.store.events("u", eid))


def test_a_failed_task_is_not_fixed_by_changing_inputs(eng):
    bad = inputs(5.0)
    bad["spec"] = {"name": "x", "parts": "nope"}
    eid = eng.submit("u", definition(), inputs=bad, requirements=REQS, auto_correct=3)
    assert follow(eng, eid) == [eid]
    stop = [e for e in eng.store.events("u", eid) if e["kind"] == "auto_correct_stopped"][0]
    assert "task failed" in stop["detail"]["reason"]


def test_automatic_correction_never_spends_credits(tmp_path):
    reg = register_builtins(Registry())
    spent = []
    reg.register("SPEND", lambda c: (spent.append(1), TaskResult(outputs={"v": c.params["x"]}))[1], repeatable=False)
    d = {"id": "s", "requirements": [{"id": "R1", "text": "v at least 5"}], "levers": [{"id": "x", "path": "x", "min": 0, "max": 20, "step": 3, "improves": {"R1": "+"}}],
         "tasks": [{"id": "gen", "type": "SPEND", "params": {"x": "${inputs.x}"}},
                   {"id": "v", "type": "ASSERT", "depends_on": ["gen"], "params": {"source": "${tasks.gen.outputs}", "checks": [{"requirement": "R1", "path": "v", "op": "ge", "value": 5}]}}]}
    e = Engine(Store(str(tmp_path / "s.db")), reg, poll_seconds=0.02)
    e.start()
    try:
        eid = e.submit("u", d, inputs={"x": 1}, auto_correct=3)
        chain = follow(e, eid)
        assert chain == [eid] and spent == [1]
        stop = [x for x in e.store.events("u", eid) if x["kind"] == "auto_correct_stopped"][0]
        assert "spend credits" in stop["detail"]["reason"]
        p = e.propose("u", eid)
        assert p["changes"] and p["autoApplicable"] is False and p["impact"]["rerunSpendsCredits"] == ["SPEND"]       # a person can still apply it, knowing the cost
    finally:
        e.stop()


def test_auto_correct_is_refused_without_levers_or_with_a_silly_budget(eng):
    with pytest.raises(DefinitionError, match="needs levers"):
        eng.submit("u", get_template("assembly_review_v1"), inputs=inputs(), requirements=REQS, auto_correct=2)
    for n in (0, 6, True, "3"):
        with pytest.raises(DefinitionError, match="autoCorrect"):
            eng.submit("u", definition(), inputs=inputs(), requirements=REQS, auto_correct=n)


def test_other_accounts_cannot_see_or_apply_proposals(eng):
    from automation import NotFound
    eid = eng.submit("u", definition(), inputs=inputs(5.0), requirements=REQS)
    settle(eng, eid)
    with pytest.raises(NotFound):
        eng.propose("someone-else", eid)
    with pytest.raises(NotFound):
        eng.apply_proposal("someone-else", eid, "x")

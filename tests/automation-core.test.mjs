// Run with: node --test tests/automation-core.test.mjs   (Node 20 or newer; no packages needed)
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const A = require("../frontend/automation-core.js");

const run = (states, over) => Object.assign({ status: "running", tasks: states.map(([id, state, extra], i) => Object.assign({ id, state, title: id, type: "X", depends_on: [], attempts: 1, max_attempts: 1 }, extra)) }, over);

test("task progress counts what ran and never uses validation words", () => {
  const p = A.taskProgress(run([["a", "completed"], ["b", "completed"], ["c", "running"], ["d", "pending"]]));
  assert.equal(p.done, 2); assert.equal(p.total, 4); assert.equal(p.percent, 50);
  assert.equal(p.text, "2 of 4 tasks done, 1 running");
  assert.ok(!/valid|check|pass|verified/i.test(p.text));
});

test("100% of tasks done is not 'Validated'", () => {
  const r = run([["a", "completed"]], { status: "completed", validation: { validated: false, note: "Not validated: 1 UNKNOWN.", requirementCounts: { PASS: 0, FAIL: 0, UNKNOWN: 1 } } });
  assert.equal(A.taskProgress(r).percent, 100);
  const b = A.validationBadge(r.validation);
  assert.equal(b.label, "Not validated"); assert.equal(b.tone, "info");
});

test("only the server's validated flag produces 'Validated'; a failed requirement is shown as failed", () => {
  assert.deepEqual(A.validationBadge({ validated: true, note: "ok", requirementCounts: { PASS: 2, FAIL: 0, UNKNOWN: 0 } }), { tone: "pass", label: "Validated", detail: "ok" });
  assert.equal(A.validationBadge({ validated: false, note: "n", requirementCounts: { PASS: 1, FAIL: 1, UNKNOWN: 0 } }).label, "Requirement failed");
  assert.equal(A.validationBadge(null).label, "Not validated");
  assert.equal(A.validationBadge({ note: "x", requirementCounts: {} }).label, "Not validated");   // a missing flag is not a pass
});

test("attention lists approvals, then failures, then what is blocked and why", () => {
  const r = run([["gen", "failed", { title: "Generate part", error: { code: "GENERATION_FAILED", message: "bad shape" } }],
                 ["chk", "blocked", { title: "Check part", depends_on: ["gen"] }], ["gate", "waiting_approval", { title: "Review" }]]);
  const a = A.attention(r);
  assert.deepEqual(a.map((x) => x.kind), ["approval", "failed", "blocked"]);
  assert.match(a[2].text, /Check part cannot run because Generate part did not finish/);
  assert.match(a[1].text, /could not be generated/);
});

test("error text says when retries ran out and never calls it a success", () => {
  const t = { attempts: 3, error: { code: "TIMEOUT", message: "The task ran longer than its time limit.", retries_exhausted: true, attempt: 3 } };
  const s = A.errorText(t);
  assert.match(s, /time limit/); assert.match(s, /tried 3 time/);
  assert.equal(A.errorText({ error: null }), "");
  assert.match(A.errorText({ attempts: 1, error: { code: "WHO_KNOWS", message: "m" } }), /task failed/);
});

test("polling stops when the run is over and is slower while it waits for a person", () => {
  assert.equal(A.pollDelayMs({ status: "completed" }), 0); assert.equal(A.pollDelayMs({ status: "failed" }), 0); assert.equal(A.pollDelayMs({ status: "cancelled" }), 0);
  assert.equal(A.pollDelayMs({ status: "running" }), 1200); assert.equal(A.pollDelayMs({ status: "waiting" }), 3000);
});

test("requirement lines parse, and mistakes say which line", () => {
  assert.deepEqual(A.parseRequirements("R1: gap at least 0.5 mm\n\nR2 - mass under 2 kg\nR3"), [{ id: "R1", text: "gap at least 0.5 mm" }, { id: "R2", text: "mass under 2 kg" }, { id: "R3", text: "" }]);
  assert.throws(() => A.parseRequirements("R1: a\nnot a requirement line"), /line 2/);
  assert.throws(() => A.parseRequirements("R1: a\nR1: b"), /twice/);
  assert.deepEqual(A.parseRequirements(""), []);
});

test("start body: template, parsed inputs, requirements and revision; bad input is explained", () => {
  const f = { template: "assembly_review_v1", inputsText: '{"spec":{"a":1},"checks":[]}', requirementsText: "R1: x", revision: " r2 " };
  assert.deepEqual(A.buildStartBody(f), { template: "assembly_review_v1", inputs: { spec: { a: 1 }, checks: [] }, requirements: [{ id: "R1", text: "x" }], projectRevision: "r2" });
  assert.throws(() => A.buildStartBody({ ...f, template: "" }), /Choose a workflow/);
  assert.throws(() => A.buildStartBody({ ...f, inputsText: "{nope" }), /not valid JSON/);
  assert.throws(() => A.buildStartBody({ ...f, inputsText: "[1]" }), /must be a JSON object/);
  assert.throws(() => A.buildStartBody({ ...f, revision: "bad rev!" }), /Revision can use/);
  assert.deepEqual(A.buildStartBody({ ...f, inputsText: "", revision: "" }).inputs, {});
});

test("input skeletons are valid JSON and keep optional steps as null, which the template reads as 'skip'", () => {
  const s = JSON.parse(A.inputsSkeleton("assembly_review_v1"));
  assert.equal(s.sweep, null); assert.equal(s.load_case, null);
  assert.deepEqual(s.checks.map((c) => c.path), ["ok", "clearances.min_non_mating_clearance_mm"]);   // real field names from assembly_analysis
  assert.equal(A.inputsSkeleton("unknown"), "{}");
});

test("server error details become one readable line", () => {
  assert.equal(A.detailText("plain"), "plain");
  assert.equal(A.detailText(["tasks: at most 100", "id: bad"]), "tasks: at most 100; id: bad");
  assert.equal(A.detailText([{ loc: ["body", "inputs"], msg: "bad" }]), "inputs: bad");
  assert.match(A.detailText(null), /not accepted/);
});

test("change form: only changed inputs, a new revision, and plain refusals", () => {
  const ok = A.buildChangeBody({ changeText: '{"x": 7}', revision: "r2", requirementsText: "R9: new limit" }, "r1");
  assert.deepEqual(ok, { inputs: { x: 7 }, projectRevision: "r2", requirements: [{ id: "R9", text: "new limit" }] });
  assert.throws(() => A.buildChangeBody({ changeText: "{}", revision: "r2" }, "r1"), /at least one input/);
  assert.throws(() => A.buildChangeBody({ changeText: '{"x":1}', revision: "" }, "r1"), /new revision/);
  assert.throws(() => A.buildChangeBody({ changeText: '{"x":1}', revision: "r1" }, "r1"), /revision you are changing/);
  assert.throws(() => A.buildChangeBody({ changeText: "{oops", revision: "r2" }, "r1"), /not valid JSON/);
});

test("impact preview in plain words, including credits and approvals", () => {
  const p = { changedInputs: ["spec"], rerun: [{ id: "a", title: "Resolve" }, { id: "g", title: "Review" }], reuse: [{ id: "c", title: "Generate part" }], rerunSpendsCredits: [] };
  const t = A.describeImpact(p);
  assert.match(t, /Changing spec runs 2 tasks again \(Resolve, Review\)/); assert.match(t, /1 task keep their results/); assert.match(t, /Approvals are asked for again/);
  assert.ok(!/credits/.test(t));
  assert.match(A.describeImpact({ ...p, reuse: [], rerunSpendsCredits: ["CAD_GENERATE"] }), /Nothing can be reused.*spend credits again \(CAD_GENERATE\)/);
});

test("starter inputs and requirements fit together for every template that has them", () => {
  for (const key of ["assembly_review_v1", "part_study_v1"]) {
    const inputs = JSON.parse(A.inputsSkeleton(key));
    const declared = A.parseRequirements(A.requirementsSkeleton(key)).map((r) => r.id);
    assert.ok(declared.length > 0, key);
    for (const c of inputs.checks) assert.ok(declared.includes(c.requirement), `${key}: check for ${c.requirement} has no requirement line`);
  }
  const p = JSON.parse(A.inputsSkeleton("part_study_v1"));
  assert.equal(p.checks[0].path, "summary.maxVonMisesMpa");                      // the real field name in the FEA result
  assert.equal(p.supports[0].selector.strategy, "minXPlanar");
  assert.equal(A.requirementsSkeleton("generate_and_check_v1"), "");
});

test("levers and automatic fixes: parsed here, refused clearly when they cannot work", () => {
  const base = { template: "assembly_review_v1", inputsText: "{}", requirementsText: "R1: x", revision: "r1" };
  const lev = '[{"id":"a","path":"x","min":0,"max":5,"step":1,"improves":{"R1":"+"}}]';
  const b = A.buildStartBody({ ...base, leversText: lev, autoCorrect: "3" });
  assert.equal(b.autoCorrect, 3); assert.equal(b.levers[0].id, "a"); assert.equal(b.template, "assembly_review_v1");
  assert.ok(!("levers" in A.buildStartBody(base)) && !("autoCorrect" in A.buildStartBody(base)));
  assert.throws(() => A.buildStartBody({ ...base, autoCorrect: "3" }), /need levers/);
  for (const bad of ["0", "6", "two", "1.5"]) assert.throws(() => A.buildStartBody({ ...base, leversText: lev, autoCorrect: bad }), /1 to 5/);
  assert.throws(() => A.buildStartBody({ ...base, leversText: "{oops" }), /not valid JSON/);
  assert.throws(() => A.buildStartBody({ ...base, leversText: '{"a":1}' }), /list of objects/);
});

test("a confirmed plan is sent as the definition and marked as the planner's; its levers satisfy auto-fix", () => {
  const planned = { id: "p", tasks: [], levers: [{ id: "a" }] };
  const b = A.buildStartBody({ planned, inputsText: "{}", requirementsText: "", revision: "", autoCorrect: "2" });
  assert.equal(b.origin, "planner"); assert.deepEqual(b.definition, planned); assert.ok(!("template" in b)); assert.equal(b.autoCorrect, 2);
  assert.throws(() => A.buildStartBody({ inputsText: "{}", requirementsText: "" }), /Choose a workflow/);
});

test("plan to form: steps in plain lines, requirements as lines to confirm, warnings for credits and heavy steps", () => {
  const plan = { name: "Clearance review", definition: { tasks: [{ id: "m", type: "ASSEMBLY_DEEP_ANALYSIS", title: "Measure" }, { id: "v", type: "ASSERT", depends_on: ["m"] }] },
                 inputs: { spec: null }, candidateRequirements: [{ id: "R1", text: "clearance at least 0.5 mm", candidate: true }], questions: ["What should `spec` be?"],
                 assumptions: ["a"], spendsCredits: ["CAD_GENERATE"], heavyTasks: ["FEA_STATIC"] };
  const f = A.planToForm(plan);
  assert.deepEqual(f.tasks, ["Measure (ASSEMBLY_DEEP_ANALYSIS)", "v (ASSERT), after m"]);
  assert.equal(f.requirementsText, "R1: clearance at least 0.5 mm"); assert.equal(JSON.parse(f.inputsText).spec, null);
  assert.equal(f.warnings.length, 2); assert.match(f.warnings[0], /spends credits \(CAD_GENERATE\)/);
  assert.deepEqual(A.parseRequirements(f.requirementsText), [{ id: "R1", text: "clearance at least 0.5 mm" }]);
});

test("proposal in plain words: the fix and what re-runs, or why there is none", () => {
  const p = { changes: [{ lever: "x" }], rationale: "R2: measured 2, needs at least 5. Move rotor_od from 300 to 280.", unresolved: [{ requirement: "R3", reason: "No lever is declared" }],
              impact: { changedInputs: ["spec"], rerun: [{ id: "a", title: "Resolve" }], reuse: [], rerunSpendsCredits: [] } };
  const t = A.describeProposal(p);
  assert.match(t, /Move rotor_od from 300 to 280/); assert.match(t, /Left for you: R3/); assert.match(t, /runs 1 task again/);
  assert.match(A.describeProposal({ changes: [], unresolved: [{ requirement: "R2", reason: "x is already at its minimum" }] }), /No automatic fix is possible\. R2: x is already at its minimum/);
  assert.doesNotMatch(A.describeProposal({ ...p, impact: { error: "boom" } }), /runs 1 task/);
});

test("inputs can be plain name: value lines, and a stray sentence is ignored", () => {
  const f = { template: "", planned: { id: "x", tasks: [] }, requirementsText: "", revision: "r1" };
  assert.deepEqual(A.buildStartBody({ ...f, inputsText: "max_length_mm: 1900\nmin_clearance_mm = 5\nname: bike\nfast: true\nnote: null" }).inputs,
    { max_length_mm: 1900, min_clearance_mm: 5, name: "bike", fast: true, note: null });
  assert.deepEqual(A.buildStartBody({ ...f, inputsText: "Overall length 1600 to 1900 mm. Nominal sizes are fine: 700c wheels." }).inputs, {});
  assert.deepEqual(A.buildStartBody({ ...f, inputsText: '{"a": 1}' }).inputs, { a: 1 });
});

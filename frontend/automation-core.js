/* NitoCAD automation page: the logic with no DOM, so it can be tested with plain node.
   automation.js (the page) and tests/automation-core.test.mjs both use this file.

   One rule shapes this file: how far the TASKS got and whether the design is VALIDATED are shown separately, in different words.
   "6 of 6 tasks done" is never worded like "checked": only the server's evidence-based validation can say "Validated". */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.NitoAutomation = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  function FormError(message) { this.name = "FormError"; this.message = message; this.stack = (new Error(message)).stack; }
  FormError.prototype = Object.create(Error.prototype);

  var TASK_LABEL = {
    pending: "Pending", ready: "Ready", running: "Running", waiting_approval: "Needs your approval",
    completed: "Done", failed: "Failed", blocked: "Blocked", cancelled: "Cancelled",
  };
  var RUN_LABEL = { running: "Running", waiting: "Waiting for you", completed: "Tasks finished", failed: "Stopped with a problem", cancelled: "Cancelled" };
  var TERMINAL_RUN = { completed: 1, failed: 1, cancelled: 1 };

  var ERROR_TEXT = {
    TIMEOUT: "It ran past its time limit.", INTERRUPTED: "The server stopped while this was running.", INPUT_MISSING: "An input it needs was not provided.",
    NO_EXECUTOR: "This kind of task is not installed on the server.", BAD_RESULT: "The task returned a result the engine would not accept.",
    BAD_PARAMS: "The task's settings are not valid.", ASSEMBLY_SPEC_INVALID: "The assembly description has problems.",
    ANALYSIS_INPUT: "The analysis could not use that input.", REJECTED: "A person rejected this step.", INSUFFICIENT_CREDITS: "Not enough credits.",
    GENERATION_FAILED: "The part could not be generated.", INTERNAL: "The task hit an unexpected error.",
  };

  var TEMPLATE_INPUTS = {
    assembly_review_v1: { spec: {}, sweep: null, stack_up: null, load_case: null,
      checks: [{ requirement: "R1", path: "ok", op: "eq", value: true }, { requirement: "R2", path: "clearances.min_non_mating_clearance_mm", op: "ge", value: 0.5 }] },
    part_study_v1: { description: "", material: { name: "6061-T6" }, supports: [{ selector: { strategy: "minXPlanar" } }],
      loads: [{ region: { selector: { strategy: "maxXPlanar" } }, force: { y: -1000, unit: "N" } }], mesh: { elementOrder: 2 },
      checks: [{ requirement: "R1", path: "summary.maxVonMisesMpa", op: "le", value: 150 }] },
    generate_and_check_v1: { description_a: "", description_b: "", checks_a: [], checks_b: [] },
  };

  /* Task progress: counts of what ran. Words chosen so they cannot be mistaken for engineering sign-off. */
  function taskProgress(run) {
    var tasks = (run && run.tasks) || [], c = {};
    tasks.forEach(function (t) { c[t.state] = (c[t.state] || 0) + 1; });
    var done = c.completed || 0, total = tasks.length;
    var parts = [done + " of " + total + " tasks done"];
    ["running", "waiting_approval", "failed", "blocked", "cancelled"].forEach(function (k) { if (c[k]) parts.push(c[k] + " " + TASK_LABEL[k].toLowerCase()); });
    return { done: done, total: total, percent: total ? Math.round(100 * done / total) : 0, counts: c, text: parts.join(", ") };
  }

  /* The validation badge. "Validated" only when the server says every declared requirement has passing evidence. */
  function validationBadge(v) {
    if (!v) return { tone: "info", label: "Not validated", detail: "No validation information yet." };
    if (v.validated) return { tone: "pass", label: "Validated", detail: v.note };
    var rc = v.requirementCounts || {};
    var tone = rc.FAIL ? "fail" : "info";
    return { tone: tone, label: rc.FAIL ? "Requirement failed" : "Not validated", detail: v.note };
  }

  function errorText(task) {
    var e = task && task.error;
    if (!e) return "";
    var base = ERROR_TEXT[e.code] || "The task failed.";
    var out = base + (e.message && e.message !== base ? " " + e.message : "");
    if (e.retries_exhausted) out += " It was tried " + (e.attempt || task.attempts) + " time(s) and still failed.";
    return out.trim();
  }

  /* What needs a person's attention, in order: approvals, failures, then what is blocked and why. */
  function attention(run) {
    var out = [], tasks = (run && run.tasks) || [], byId = {};
    tasks.forEach(function (t) { byId[t.id] = t; });
    tasks.forEach(function (t) {
      if (t.state === "waiting_approval") out.push({ kind: "approval", task: t.id, text: (t.title || t.id) + " is waiting for your decision." });
    });
    tasks.forEach(function (t) {
      if (t.state === "failed") out.push({ kind: "failed", task: t.id, text: (t.title || t.id) + " failed. " + errorText(t) });
    });
    tasks.forEach(function (t) {
      if (t.state !== "blocked") return;
      var why = (t.depends_on || []).filter(function (d) { var s = byId[d] && byId[d].state; return s === "failed" || s === "blocked" || s === "cancelled"; });
      out.push({ kind: "blocked", task: t.id, text: (t.title || t.id) + " cannot run because " + why.map(function (d) { return (byId[d].title || d); }).join(", ") + " did not finish." });
    });
    return out;
  }

  function isFinished(run) { return !!(run && TERMINAL_RUN[run.status]); }
  function pollDelayMs(run) { return isFinished(run) ? 0 : run && run.status === "waiting" ? 3000 : 1200; }

  /* "R1: gap at least 0.5 mm" per line -> [{id, text}] */
  function parseRequirements(text) {
    var out = [], seen = {};
    String(text || "").split(/\r?\n/).forEach(function (line, i) {
      line = line.trim();
      if (!line) return;
      var m = /^([A-Za-z][A-Za-z0-9_.\-]{0,47})\s*[:\-]\s*(.*)$/.exec(line) || /^([A-Za-z][A-Za-z0-9_.\-]{0,47})$/.exec(line);
      if (!m) throw new FormError("Requirement line " + (i + 1) + " should look like R1: gap at least 0.5 mm (an id, a colon, then the words).");
      if (seen[m[1]]) throw new FormError("Requirement " + m[1] + " appears twice.");
      seen[m[1]] = 1;
      out.push({ id: m[1], text: (m[2] || "").trim().slice(0, 300) });
    });
    return out;
  }

  /* Plain "name: value" lines (or "name = value"), one per line. Numbers, true, false and null are read as such, anything else stays text.
     Lines that are not in that form are ignored, so a sentence typed here by mistake does no harm. */
  function parseKeyValueLines(t) {
    var out = {};
    t.split(/\r?\n/).forEach(function (line) {
      var m = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*?)\s*$/.exec(line);
      if (!m) return;
      var raw = m[2].replace(/^["']|["']$/g, ""), low = raw.toLowerCase();
      out[m[1]] = raw === "" || low === "null" ? null : low === "true" ? true : low === "false" ? false : (/^-?\d+(\.\d+)?$/.test(raw) ? Number(raw) : raw);
    });
    return out;
  }

  /* Inputs and changed inputs. JSON still works when the text starts with { or [. Anything else is read as plain "name: value" lines. */
  function parseJsonObject(text, what) {
    var t = String(text || "").trim();
    if (!t) return {};
    if (t[0] !== "{" && t[0] !== "[") return parseKeyValueLines(t);
    var v;
    try { v = JSON.parse(t); } catch (e) { throw new FormError(what + " is not valid JSON: " + String(e.message).slice(0, 120)); }
    if (!v || typeof v !== "object" || Array.isArray(v)) throw new FormError(what + " must be a JSON object, like { \"spec\": { } }.");
    return v;
  }

  /* Levers: inputs a fix may change. A JSON list; the server checks each one (bounds, direction) and says what is wrong. */
  function parseLevers(text) {
    var t = String(text || "").trim();
    if (!t) return null;
    var v;
    try { v = JSON.parse(t); } catch (e) { throw new FormError("Levers is not valid JSON: " + String(e.message).slice(0, 120)); }
    if (!Array.isArray(v) || !v.every(function (x) { return x && typeof x === "object" && !Array.isArray(x); })) throw new FormError("Levers must be a JSON list of objects.");
    return v;
  }

  /* form: {template | planned, inputsText, requirementsText, revision, leversText, autoCorrect} -> the body for POST /automation/executions.
     A confirmed plan from the planner is sent as the definition, marked as coming from the planner. */
  function buildStartBody(form) {
    if (!form.template && !form.planned) throw new FormError("Choose a workflow.");
    var rev = String(form.revision || "r1").trim() || "r1";
    if (!/^[A-Za-z0-9_.\-]{1,40}$/.test(rev)) throw new FormError("Revision can use letters, digits, dot, dash and underscore, up to 40 characters.");
    var body = { inputs: parseJsonObject(form.inputsText, "Inputs"), requirements: parseRequirements(form.requirementsText), projectRevision: rev };
    if (form.planned) { body.definition = form.planned; body.origin = "planner"; } else body.template = form.template;
    var levers = parseLevers(form.leversText);
    if (levers) body.levers = levers;
    var n = String(form.autoCorrect === undefined || form.autoCorrect === null ? "" : form.autoCorrect).trim();
    if (n) {
      if (!/^[1-5]$/.test(n)) throw new FormError("Automatic fixes: a whole number from 1 to 5, or leave it empty.");
      if (!levers && !(form.planned && form.planned.levers && form.planned.levers.length)) throw new FormError("Automatic fixes need levers: say which inputs a fix may change, how far, and which requirement they help.");
      body.autoCorrect = Number(n);
    }
    return body;
  }

  /* A proposal for fixing failed requirements, in plain words. */
  function describeProposal(p) {
    if (!p) return "";
    if (!p.changes || !p.changes.length) {
      var why = (p.unresolved || []).map(function (u) { return u.requirement + ": " + u.reason; }).join(" ");
      return "No automatic fix is possible." + (why ? " " + why : "");
    }
    var out = p.rationale;
    if (p.unresolved && p.unresolved.length) out += " Left for you: " + p.unresolved.map(function (u) { return u.requirement + " (" + u.reason + ")"; }).join(" ");
    if (p.impact && !p.impact.error) out += " " + describeImpact(p.impact);
    return out;
  }

  /* A drafted plan -> what the start form needs, and plain lines for the person to check. */
  function planToForm(plan) {
    var tasks = (plan.definition.tasks || []).map(function (t) {
      return (t.title || t.id) + " (" + t.type + ")" + (t.depends_on && t.depends_on.length ? ", after " + t.depends_on.join(", ") : "");
    });
    return {
      name: plan.name, definition: plan.definition, tasks: tasks,
      inputsText: JSON.stringify(plan.inputs || {}, null, 2),
      requirementsText: (plan.candidateRequirements || []).map(function (r) { return r.id + ": " + (r.text || ""); }).join("\n"),
      questions: plan.questions || [], assumptions: plan.assumptions || [],
      warnings: (plan.spendsCredits && plan.spendsCredits.length ? ["This plan spends credits (" + plan.spendsCredits.join(", ") + ")."] : [])
        .concat(plan.heavyTasks && plan.heavyTasks.length ? ["Heavy analysis steps run one at a time and can take minutes."] : []),
    };
  }

  var TEMPLATE_REQS = {
    assembly_review_v1: "R1: assembly resolves without errors\nR2: non-mating clearance at least 0.5 mm",
    part_study_v1: "R1: peak von Mises stress at most 150 MPa",
  };
  function requirementsSkeleton(templateKey) { return TEMPLATE_REQS[templateKey] || ""; }

  function inputsSkeleton(templateKey) { return JSON.stringify(TEMPLATE_INPUTS[templateKey] || {}, null, 2); }

  /* The change form: only the inputs that change, a new revision, optional extra requirements. */
  function buildChangeBody(form, currentRevision) {
    var patch = parseJsonObject(form.changeText, "Changed inputs");
    if (!Object.keys(patch).length) throw new FormError("Give at least one input to change, for example { \"x\": 7 }.");
    var rev = String(form.revision || "").trim();
    if (!rev) throw new FormError("Give the new revision, for example r2.");
    if (!/^[A-Za-z0-9_.\-]{1,40}$/.test(rev)) throw new FormError("Revision can use letters, digits, dot, dash and underscore, up to 40 characters.");
    if (rev === currentRevision) throw new FormError("That is the revision you are changing. Use a new one.");
    return { inputs: patch, projectRevision: rev, requirements: parseRequirements(form.requirementsText) };
  }

  /* Plain-words summary of an impact preview. */
  function describeImpact(p) {
    if (!p) return "";
    var n = function (a) { return a.length + " task" + (a.length === 1 ? "" : "s"); };
    var names = function (a) { return a.map(function (t) { return t.title || t.id; }).join(", "); };
    var out = "Changing " + p.changedInputs.join(", ") + " runs " + n(p.rerun) + " again (" + names(p.rerun) + ").";
    out += p.reuse.length ? " " + n(p.reuse) + " keep their results and evidence (" + names(p.reuse) + ")." : " Nothing can be reused.";
    out += " Approvals are asked for again.";
    if (p.rerunSpendsCredits && p.rerunSpendsCredits.length) out += " This will spend credits again (" + p.rerunSpendsCredits.join(", ") + ").";
    return out;
  }

  function formatTime(sec) {
    if (!sec) return "";
    var d = new Date(sec * 1000), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  function detailText(d) {
    if (typeof d === "string") return d;
    if (Array.isArray(d)) return d.map(function (x) { return x && x.msg ? (x.loc ? x.loc.filter(function (p) { return p !== "body"; }).join(".") + ": " : "") + x.msg : String(x); }).join("; ");
    return "That was not accepted. Check the inputs and try again.";
  }

  return { FormError: FormError, TASK_LABEL: TASK_LABEL, RUN_LABEL: RUN_LABEL, taskProgress: taskProgress, validationBadge: validationBadge,
           errorText: errorText, attention: attention, isFinished: isFinished, pollDelayMs: pollDelayMs, parseRequirements: parseRequirements,
           buildStartBody: buildStartBody, parseLevers: parseLevers, describeProposal: describeProposal, planToForm: planToForm, buildChangeBody: buildChangeBody, describeImpact: describeImpact, inputsSkeleton: inputsSkeleton, requirementsSkeleton: requirementsSkeleton, formatTime: formatTime, detailText: detailText };
});

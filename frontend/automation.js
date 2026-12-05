/* NitoCAD automation page (embedded in the Workspace as a tool, also usable on its own): start a run, watch it, approve gates.
   The logic lives in automation-core.js (tested with node). This file is the DOM. Every outside string is set with
   textContent only, so a task name or an error message cannot inject markup. */
(function () {
  "use strict";
  var A = window.NitoAutomation, Auth = window.NitoAuth, BASE = Auth.API_BASE;
  var $ = function (id) { return document.getElementById(id); };
  var S = { runId: null, timer: null, templates: [], open: {}, revision: null, planned: null, proposalId: null };

  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === "text") n.textContent = attrs[k]; else if (k === "class") n.className = attrs[k]; else n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { if (c) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function show(signedIn) { $("gate").style.display = signedIn ? "none" : "block"; $("app").style.display = signedIn ? "block" : "none"; }
  function say(id, msg) { var n = $(id); n.textContent = msg || ""; n.style.display = msg ? "block" : "none"; }

  async function call(path, method, body) {
    var s = Auth.getSession();
    if (!s) { show(false); return { error: "Please sign in first." }; }
    var res;
    try {
      res = await fetch(BASE + path, { method: method, headers: Object.assign({ Authorization: "Bearer " + s.session_id }, body ? { "Content-Type": "application/json" } : {}), body: body ? JSON.stringify(body) : undefined });
    } catch (e) { return { error: "Could not reach the server. Check your connection." }; }
    if (res.status === 401) { Auth.clearSession(); show(false); return { error: "Your session ended. Sign in again." }; }
    var data = null; try { data = await res.json(); } catch (e) { /* empty body */ }
    if (!res.ok) return { error: res.status === 429 ? "Too many requests. Wait a minute and try again." : A.detailText(data && data.detail) };
    return { data: data };
  }

  /* ------------------------------------------------------------ start a run */
  function fillTemplates(list) {
    var sel = $("tpl"); clear(sel);
    list.forEach(function (t) {
      var o = el("option", { value: t.key, text: t.name + " (" + t.tasks + " tasks)" + (t.available ? "" : " - not installed on this server") });
      if (!t.available) o.disabled = true;
      sel.appendChild(o);
    });
    var first = list.filter(function (t) { return t.available; })[0];
    if (first) { sel.value = first.key; $("inputs").value = A.inputsSkeleton(first.key); $("reqs").value = A.requirementsSkeleton(first.key); }
  }
  async function start() {
    say("startErr", "");
    var body;
    try { body = A.buildStartBody({ template: S.planned ? "" : $("tpl").value, planned: S.planned ? S.planned.definition : null, inputsText: $("inputs").value,
                                      requirementsText: $("reqs").value, revision: $("rev").value, leversText: $("levers").value, autoCorrect: $("auto").value }); }
    catch (e) { say("startErr", e.message); return; }
    $("go").disabled = true;
    var r = await call("/automation/executions", "POST", body);
    $("go").disabled = false;
    if (r.error) { say("startErr", r.error); return; }
    openRun(r.data.executionId); loadRuns();
  }

  /* ------------------------------------------------------------ the planner */
  async function draftPlan() {
    say("planErr", ""); $("planOut").style.display = "none";
    var goal = $("goal").value.trim();
    if (goal.length < 10) { say("planErr", "Describe what you want in a sentence or two."); return; }
    $("planBtn").disabled = true; $("planBtn").textContent = "Drafting...";
    var r = await call("/automation/plan", "POST", { goal: goal });
    $("planBtn").disabled = false; $("planBtn").textContent = "Draft a workflow";
    if (r.error) { say("planErr", r.error); return; }
    var f = A.planToForm(r.data); S.draft = f;
    $("planName").textContent = f.name;
    var ol = $("planTasks"); clear(ol); f.tasks.forEach(function (t) { ol.appendChild(el("li", { text: t })); });
    var notes = $("planNotes"); clear(notes);
    f.warnings.forEach(function (w) { notes.appendChild(el("div", { class: "warn", text: w })); });
    if (f.questions.length) { notes.appendChild(el("p", { class: "note", text: "Questions for you:" })); f.questions.forEach(function (q) { notes.appendChild(el("div", { class: "note", text: "- " + q })); }); }
    if (f.assumptions.length) { notes.appendChild(el("p", { class: "note", text: "Assumptions it made:" })); f.assumptions.forEach(function (q) { notes.appendChild(el("div", { class: "note", text: "- " + q })); }); }
    $("planOut").style.display = "block";
  }
  function usePlan() {
    if (!S.draft) return;
    S.planned = S.draft;
    var sel = $("tpl"), old = sel.querySelector("option[data-planned]");
    if (old) old.remove();
    var o = el("option", { value: "__planned__", text: "Planned: " + S.planned.name, "data-planned": "1" });
    sel.insertBefore(o, sel.firstChild); sel.value = "__planned__";
    $("inputs").value = S.planned.inputsText; $("reqs").value = S.planned.requirementsText;
    $("planOut").style.display = "none";
    say("startErr", "Check the inputs and the requirements below. The requirements are suggestions until you start the run.");
    $("startErr").className = "warn";
    $("inputs").scrollIntoView({ behavior: "smooth", block: "center" });
  }
  function dropPlan() { S.draft = null; $("planOut").style.display = "none"; }

  /* ------------------------------------------------------------ the list of runs */
  async function loadRuns() {
    var r = await call("/automation/executions", "GET");
    var box = $("runs"); clear(box);
    if (r.error) { box.appendChild(el("p", { class: "err", text: r.error })); return; }
    var runs = r.data.executions || [];
    if (!runs.length) { box.appendChild(el("p", { class: "note", text: "No runs yet." })); return; }
    runs.slice(0, 12).forEach(function (x) {
      var b = el("button", { type: "button", class: "runrow" }, [
        el("b", { text: x.name }), el("span", { class: "note", text: " " + (A.RUN_LABEL[x.status] || x.status) + " - " + A.formatTime(x.created) })]);
      b.addEventListener("click", function () { openRun(x.id); });
      box.appendChild(b);
    });
  }

  /* ------------------------------------------------------------ the execution monitor */
  function openRun(id) { S.runId = id; S.open = {}; $("monitor").style.display = "block"; poll(); $("monitor").scrollIntoView({ behavior: "smooth", block: "start" }); }
  async function poll() {
    clearTimeout(S.timer);
    var id = S.runId; if (!id) return;
    var r = await call("/automation/executions/" + encodeURIComponent(id), "GET");
    if (id !== S.runId) return;
    if (r.error) { say("monErr", r.error); S.timer = setTimeout(poll, 4000); return; }
    say("monErr", ""); render(r.data);
    var d = A.pollDelayMs(r.data);
    if (d) S.timer = setTimeout(poll, d); else { loadRuns(); loadEvents(id); }
  }

  function render(run) {
    $("monTitle").textContent = run.name + " (revision " + run.project_revision + ")";
    var st = $("monState"); st.textContent = A.RUN_LABEL[run.status] || run.status; st.className = "pill " + (run.status === "failed" ? "fail" : run.status === "completed" ? "info" : "run");
    var pr = A.taskProgress(run);
    $("monBar").style.width = pr.percent + "%"; $("monProg").textContent = pr.text;
    var vb = A.validationBadge(run.validation);
    var badge = $("valBadge"); badge.textContent = vb.label; badge.className = "pill " + vb.tone; $("valNote").textContent = vb.detail;

    var att = $("attn"); clear(att);
    A.attention(run).forEach(function (a) { att.appendChild(el("div", { class: a.kind === "approval" ? "warn" : "err", text: a.text })); });

    var list = $("tasks"); clear(list);
    run.tasks.forEach(function (t) {
      var head = el("button", { type: "button", class: "taskrow", "aria-expanded": S.open[t.id] ? "true" : "false" }, [
        el("span", { class: "dot s-" + t.state }), el("b", { text: t.title || t.id }),
        el("span", { class: "note", text: " " + t.type + (t.reused_from ? " - reused" : "") }), el("span", { class: "taskstate", text: A.TASK_LABEL[t.state] || t.state })]);
      head.addEventListener("click", function () { S.open[t.id] = !S.open[t.id]; render(run); });
      var li = el("div", { class: "task" }, [head]);
      if (S.open[t.id]) li.appendChild(taskDetail(run, t));
      list.appendChild(li);
    });

    var rq = $("reqTable"); clear(rq);
    var rows = (run.validation && run.validation.requirements) || [];
    if (!rows.length) rq.appendChild(el("p", { class: "note", text: "No requirements were declared for this run, so nothing can be marked validated." }));
    rows.forEach(function (r) {
      rq.appendChild(el("div", { class: "check" }, [el("b", { class: r.status === "PASS" ? "pass" : r.status === "FAIL" ? "fail" : "info", text: r.status }),
        el("span", { text: r.id + (r.text ? ": " + r.text : "") + " (" + r.evidenceCount + " evidence record" + (r.evidenceCount === 1 ? "" : "s") + ")" })]));
    });
    $("cancel").style.display = A.isFinished(run) ? "none" : "inline-flex";
    S.revision = run.project_revision;
    var sup = $("superseded"); clear(sup);
    if (run.superseded_by) {
      var nb = el("button", { type: "button", class: "linkbtn", text: "the next revision" });
      nb.addEventListener("click", function () { openRun(run.superseded_by); });
      sup.appendChild(el("span", { text: "This revision was replaced by an automatic fix: " })); sup.appendChild(nb);
    }
    loadFix(run);
    $("changeBox").style.display = run.status === "running" ? "none" : "block";
    var lin = $("lineage"); clear(lin);
    if (run.parent_id) {
      var back = el("button", { type: "button", class: "linkbtn", text: "the earlier revision" });
      back.addEventListener("click", function () { openRun(run.parent_id); });
      lin.appendChild(el("span", { class: "note", text: "Next revision after " }));
      lin.appendChild(back);
      lin.appendChild(el("span", { class: "note", text: ". Inputs changed: " + (run.changed_inputs || []).join(", ") + "." }));
    }
  }

  function taskDetail(run, t) {
    var box = el("div", { class: "taskdetail" });
    box.appendChild(el("p", { class: "note", text: "Attempts: " + t.attempts + " of " + t.max_attempts + (t.started ? " - started " + A.formatTime(t.started) : "") + (t.finished ? " - finished " + A.formatTime(t.finished) : "") }));
    if (t.depends_on && t.depends_on.length) box.appendChild(el("p", { class: "note", text: "Needs: " + t.depends_on.join(", ") }));
    if (t.reused_from) box.appendChild(el("p", { class: "note", text: "Reused from the earlier revision: nothing it depends on changed, so it was not run again." }));
    if (t.error) box.appendChild(el("div", { class: "err", text: A.errorText(t) }));
    if (t.state === "waiting_approval") {
      var note = el("input", { type: "text", maxlength: "500", placeholder: "Note (optional)", "aria-label": "Decision note" });
      var yes = el("button", { type: "button", class: "btn", text: "Approve" }), no = el("button", { type: "button", class: "btn ghost", text: "Reject" });
      var decide = async function (d) {
        yes.disabled = no.disabled = true;
        var r = await call("/automation/executions/" + encodeURIComponent(run.id) + "/tasks/" + encodeURIComponent(t.id) + "/decision", "POST", { decision: d, note: note.value });
        if (r.error) say("monErr", r.error); poll();
      };
      yes.addEventListener("click", function () { decide("approve"); }); no.addEventListener("click", function () { decide("reject"); });
      box.appendChild(el("div", { class: "row" }, [note, yes, no]));
    }
    if (t.type === "ASSEMBLY_PACKAGE" && t.state === "completed") {
      var dl = el("button", { type: "button", class: "btn ghost", text: "Download package (zip)" });
      dl.addEventListener("click", function () { downloadPackage(run.id, t.id, dl); });
      box.appendChild(el("div", { class: "row" }, [dl]));
    }
    if (t.outputs) box.appendChild(el("details", {}, [el("summary", { text: "Output" }), el("pre", { class: "mono scroll", text: JSON.stringify(t.outputs, null, 2).slice(0, 20000) })]));
    return box;
  }

  async function loadEvents(id) {
    var r = await call("/automation/executions/" + encodeURIComponent(id) + "/events", "GET");
    var box = $("events"); clear(box);
    if (r.error) return;
    r.data.events.forEach(function (e) { box.appendChild(el("div", { class: "note mono", text: A.formatTime(e.at).slice(11) + "  " + e.kind + (e.task ? "  " + e.task : "") })); });
  }

  function changeForm() { return { changeText: $("changeText").value, revision: $("newRev").value, requirementsText: $("changeReqs").value }; }
  async function preview() {
    say("changeErr", ""); $("impactText").textContent = "";
    var body; try { body = A.buildChangeBody(changeForm(), S.revision); } catch (e) { say("changeErr", e.message); return; }
    var r = await call("/automation/executions/" + encodeURIComponent(S.runId) + "/impact", "POST", body);
    if (r.error) { say("changeErr", r.error); return; }
    $("impactText").textContent = A.describeImpact(r.data);
  }
  async function rerun() {
    say("changeErr", "");
    var body; try { body = A.buildChangeBody(changeForm(), S.revision); } catch (e) { say("changeErr", e.message); return; }
    $("rerunBtn").disabled = true;
    var r = await call("/automation/executions/" + encodeURIComponent(S.runId) + "/rerun", "POST", body);
    $("rerunBtn").disabled = false;
    if (r.error) { say("changeErr", r.error); return; }
    $("changeText").value = ""; $("changeReqs").value = ""; $("newRev").value = ""; $("impactText").textContent = "";
    openRun(r.data.executionId); loadRuns();
  }

  /* ------------------------------------------------------------ suggested fix, package download */
  var fixFor = null;
  async function loadFix(run) {
    var fixBox = $("fixBox");
    var fails = ((run.validation && run.validation.requirementCounts) || {}).FAIL || 0;
    if (run.status === "running" || run.superseded_by || !fails) { fixBox.style.display = "none"; fixFor = null; S.proposalId = null; return; }
    var key = run.id + ":" + run.updated;
    if (fixFor === key) return;
    fixFor = key;
    var r = await call("/automation/executions/" + encodeURIComponent(run.id) + "/proposals", "GET");
    if (S.runId !== run.id) return;
    if (r.error) { fixBox.style.display = "none"; return; }
    fixBox.style.display = "block"; say("fixErr", "");
    $("fixText").textContent = A.describeProposal(r.data);
    S.proposalId = r.data.id; S.proposalRevision = r.data.suggestedRevision;
    var btn = $("fixBtn"); btn.style.display = r.data.id ? "inline-flex" : "none";
    btn.textContent = r.data.autoApplicable ? "Apply and run next revision" : "Apply (this spends credits) and run next revision";
  }
  async function applyFix() {
    if (!S.proposalId) return;
    var btn = $("fixBtn");
    if (btn.textContent.indexOf("spends credits") >= 0 && !confirm("This fix re-generates a part and will spend credits again. Continue?")) return;
    btn.disabled = true;
    var r = await call("/automation/executions/" + encodeURIComponent(S.runId) + "/proposals/apply", "POST", { proposalId: S.proposalId, projectRevision: S.proposalRevision });
    btn.disabled = false;
    if (r.error) { say("fixErr", r.error); return; }
    fixFor = null; openRun(r.data.executionId); loadRuns();
  }
  async function downloadPackage(runId, taskId, btn) {
    var s = Auth.getSession(); if (!s) return;
    btn.disabled = true;
    try {
      var res = await fetch(BASE + "/automation/executions/" + encodeURIComponent(runId) + "/tasks/" + encodeURIComponent(taskId) + "/package", { headers: { Authorization: "Bearer " + s.session_id } });
      if (!res.ok) { var d = null; try { d = await res.json(); } catch (e) { /* none */ } say("monErr", A.detailText(d && d.detail)); btn.disabled = false; return; }
      var url = URL.createObjectURL(await res.blob()), a = document.createElement("a");
      a.href = url; a.download = "package-" + taskId + ".zip"; document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 4000);
    } catch (e) { say("monErr", "Could not download the package. Check your connection."); }
    btn.disabled = false;
  }

  async function cancel() {
    if (!S.runId || !confirm("Stop this run? Work already done is kept; nothing more will start.")) return;
    var r = await call("/automation/executions/" + encodeURIComponent(S.runId) + "/cancel", "POST");
    if (r.error) say("monErr", r.error); poll();
  }

  async function init() {
    show(!!Auth.getSession());
    $("tpl").addEventListener("change", function () {
      if ($("tpl").value === "__planned__") return;
      S.planned = null; $("startErr").className = "err";
      $("inputs").value = A.inputsSkeleton($("tpl").value); $("reqs").value = A.requirementsSkeleton($("tpl").value);
    });
    $("planBtn").addEventListener("click", draftPlan); $("usePlan").addEventListener("click", usePlan); $("dropPlan").addEventListener("click", dropPlan);
    $("fixBtn").addEventListener("click", applyFix);
    $("go").addEventListener("click", start); $("cancel").addEventListener("click", cancel);
    $("previewBtn").addEventListener("click", preview); $("rerunBtn").addEventListener("click", rerun);
    $("evToggle").addEventListener("toggle", function () { if ($("evToggle").open && S.runId) loadEvents(S.runId); });
    if (!Auth.getSession()) return;
    var t = await call("/automation/templates", "GET");
    if (t.error) { say("startErr", t.error); } else { S.templates = t.data.templates; fillTemplates(S.templates); }
    loadRuns();
    var m = /[?&#]run=([A-Za-z0-9_\-]+)/.exec(location.search + location.hash);
    if (m) openRun(m[1]);
  }
  init();
})();

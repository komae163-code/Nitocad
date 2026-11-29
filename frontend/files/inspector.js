/* NitoCAD Workspace: the "Engineering state" strip at the top of a part's Specs tab.
   Pure functions, no DOM, tested with node. It only summarises what the app really holds for this version:
   the requirements the person added (Meets / Breaks / Not measured), the manufacturability checks that were run, the version and
   whether the files are generated. It never says a part is "valid" or "certified": the strongest thing it says is that what was
   checked was met, and it says how much was checked. */

export const STATE = {
  unknown: { label: "Not checked", cls: "nc", note: "Nothing has been measured against this version yet. Add a requirement or run a check." },
  partial: { label: "Partly checked", cls: "info", note: "What was measured is fine, but some things are not measured yet." },
  pass: { label: "Meets what was checked", cls: "ok", note: "Only what is listed below was checked. This is not a certification." },
  review: { label: "Review", cls: "warn", note: "A check found something worth a look." },
  fail: { label: "Problem found", cls: "bad", note: "A requirement is broken or a check found a problem." },
};

const count = (list, status) => list.filter((x) => x && x.status === status).length;
const plural = (n, one, many) => n + " " + (n === 1 ? one : many);

/* part: {reqResults: [{status}], checks: {proc: {checks: [{status}]}}, paid}, ctx: {versionIndex, versionCount, processLabels} */
export function engineeringState(part, ctx) {
  part = part || {}; ctx = ctx || {};
  const reqs = Array.isArray(part.reqResults) ? part.reqResults : [];
  const procs = part.checks && typeof part.checks === "object" ? Object.entries(part.checks).filter(([, r]) => r && Array.isArray(r.checks)) : [];
  const labels = ctx.processLabels || {};

  const reqPass = count(reqs, "pass"), reqFail = count(reqs, "fail"), reqUnknown = reqs.length - reqPass - reqFail;
  let chkFail = 0, chkWarn = 0, chkPass = 0, chkNot = 0;
  const procRows = procs.map(([id, r]) => {
    const f = count(r.checks, "fail"), w = count(r.checks, "warn"), p = count(r.checks, "pass"), n = count(r.checks, "not_checked");
    chkFail += f; chkWarn += w; chkPass += p; chkNot += n;
    const bits = [];
    if (f) bits.push(plural(f, "problem", "problems")); if (w) bits.push(w + " to review"); if (p) bits.push(p + " OK"); if (n) bits.push(n + " not checked");
    return [labels[id] || id, bits.join(", ") || "No findings"];
  });

  let state;
  if (reqFail || chkFail) state = "fail";
  else if (chkWarn) state = "review";
  else if (!reqs.length && !procs.length) state = "unknown";
  else if (reqUnknown || chkNot || (!reqs.length && !chkPass)) state = reqPass || chkPass ? "partial" : "unknown";
  else state = "pass";

  const rows = [];
  if (ctx.versionCount > 0) rows.push(["Version", "v" + (ctx.versionIndex + 1) + " of " + ctx.versionCount]);
  rows.push(["Files", part.paid ? "Generated" : "Free preview (STL only)"]);
  if (reqs.length) {
    const bits = [];
    if (reqPass) bits.push(reqPass + " met"); if (reqFail) bits.push(reqFail + " broken"); if (reqUnknown) bits.push(reqUnknown + " not measured");
    rows.push(["Requirements", bits.join(", ")]);
  } else rows.push(["Requirements", "None added"]);
  if (procRows.length) procRows.forEach(([k, v]) => rows.push([k + " check", v]));
  else rows.push(["Manufacturability", "Not run"]);

  return { state, ...STATE[state], rows, counts: { reqPass, reqFail, reqUnknown, chkFail, chkWarn, chkPass, chkNot } };
}

export function stateHtml(s, esc) {
  return `<div class="est" data-state="${esc(s.state)}"><div class="est-top"><b>Engineering state</b><span class="chk-tag ${esc(s.cls)}">${esc(s.label)}</span></div>` +
    `<div class="est-rows">${s.rows.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}</div>` +
    `<p class="est-note">${esc(s.note)}</p></div>`;
}

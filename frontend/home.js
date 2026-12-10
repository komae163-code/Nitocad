/* NitoCAD Workspace: the Home screen (what a signed-in person sees before a design has started).
   Pure functions only, no DOM and no network, so every line of it is tested with node.
   studio.js passes in what it knows (chats, AI tiers, name) and puts the returned HTML into the thread.

   Home shows only what the app really has: the AI classes (DeepSeek, GPT, Claude) rather than provider names, the person's real
   recent designs, and the examples and tools that exist. It invents no credit balance: usage and plans live where they already do. */

export const FIELDS = [
  { id: "mechanical", label: "Mechanical part", seed: "I want to design a mechanical part" },
  { id: "machine", label: "Machine or vehicle", seed: "I want to create a machine" },
  { id: "building", label: "Building or structure", seed: "I want to design a small building" },
  { id: "electronics", label: "Electronics board", seed: "I want to design a circuit board" },
  { id: "aerospace", label: "Aircraft part", seed: "I want to design a wing" },
];

export const LEVELS = [
  { id: "new", label: "I'm new to CAD" },
  { id: "some", label: "I have some experience" },
  { id: "expert", label: "I'm an experienced designer" },
];

export const LEVEL_HINT = {
  new: "New to CAD? Just say what it should do. I ask for anything that is missing, and you can change it by chatting.",
  some: "Give sizes and material if you know them. Everything stays editable.",
  expert: "Be as exact as you like: dimensions, tolerances, materials. Check every revision in the report.",
};

/* [title, prompt, shape, category]. The first four are the app's long-standing starters. */
export const EXAMPLES = [
  ["Motor mount", "Mounting bracket for a 50mm stepper motor, 4 holes, 5mm fillets, 3mm thick", "bracket", "Mechanical part"],
  ["Spur gear", "Gear with 24 teeth, module 2, 10mm thick, 6mm bore", "gear", "Mechanical part"],
  ["Enclosure", "Box enclosure 100x80x50mm, 3mm walls, with lid", "box", "Enclosure"],
  ["Drive shaft", "Shaft 12mm diameter, 120mm long, 1mm chamfer", "shaft", "Mechanical part"],
];
/* The vehicle starters of the Assembly tool. */
export const MACHINE_EXAMPLES = [
  ["Wheelbarrow", "I want to create a wheelbarrow", "assembly", "Machine or vehicle"],
  ["Bicycle", "I want to create a bicycle", "assembly", "Machine or vehicle"],
  ["Two-axle cart", "I want to create a two axle cart", "assembly", "Machine or vehicle"],
  ["RC helicopter", "I want to create an RC helicopter", "assembly", "Machine or vehicle"],
];

export const NAV = [
  { id: "home", label: "Home" }, { id: "projects", label: "Projects" }, { id: "templates", label: "Templates" }, { id: "credits", label: "Plans" },
];

/* ---------------------------------------------------------------- small helpers */

/* the app's esc() leaves quotes alone (fine in text), so anything placed inside an attribute also gets its quotes escaped */
const attr = (esc, v) => esc(v).replace(/"/g, "&quot;");

export function greeting(date) {
  const h = date.getHours();
  return h < 5 ? "Hello" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/* A friendly first name from a sign-in email. A wallet address has no name: return "" and the greeting stands alone. */
export function firstName(identity) {
  const s = String(identity || "");
  if (!s.includes("@")) return "";
  const word = s.split("@")[0].split(/[._+\-0-9]+/).filter(Boolean)[0] || "";
  return word.length >= 2 ? word[0].toUpperCase() + word.slice(1).toLowerCase() : "";
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
export function editedWhen(ts, now) {
  const n = new Date(now), t = new Date(ts);
  const days = Math.round((dayStart(n) - dayStart(t)) / 864e5);
  if (days <= 0) return "Edited today";
  if (days === 1) return "Edited yesterday";
  if (days < 7) return "Edited " + days + " days ago";
  return "Edited " + MONTHS[t.getMonth()] + " " + t.getDate() + (t.getFullYear() !== n.getFullYear() ? ", " + t.getFullYear() : "");
}

/* The shape and the kind of a project from its title alone (the list does not carry the parts until a chat is opened). */
export function shapeFromTitle(title) {
  const t = String(title || "").toLowerCase();
  if (/gear|sprocket|pulley/.test(t)) return "gear";
  if (/shaft|axle|rod|coupling|pin\b/.test(t)) return "shaft";
  if (/box|enclosure|case|housing|lid/.test(t)) return "box";
  if (/assembly|vehicle|cart|barrow|bicycle|helicopter|locomotive|machine|robot/.test(t)) return "assembly";
  if (/bracket|mount|plate|flange|angle|holder/.test(t)) return "bracket";
  return "box";
}
const SHAPE_KIND = { gear: "Gear", shaft: "Shaft", box: "Enclosure", assembly: "Assembly", bracket: "Bracket" };

export function recentProjects(chats, now, limit) {
  return (chats || [])
    .filter((c) => c && ((c.messages && c.messages.length) || c.count))
    .slice().sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
    .slice(0, limit || 3)
    .map((c) => {
      const shape = shapeFromTitle(c.title);
      return { id: c.id, title: c.title || "Untitled design", shape, kind: SHAPE_KIND[shape], when: editedWhen(c.updatedAt || now, now) };
    });
}

export function examplesFor(field) { return field === "machine" ? MACHINE_EXAMPLES : EXAMPLES; }

/* ---------------------------------------------------------------- first-time choices (kept on this device) */

export const ONBOARD_KEY = "nitocad_home_v1";
export function readOnboarding(storage) {
  const blank = { done: false, field: null, level: null };
  try {
    const v = JSON.parse(storage.getItem(ONBOARD_KEY) || "null");
    if (!v || typeof v !== "object") return blank;
    return {
      done: v.done === true,
      field: FIELDS.some((f) => f.id === v.field) ? v.field : null,
      level: LEVELS.some((l) => l.id === v.level) ? v.level : null,
    };
  } catch (e) { return blank; }
}
export function saveOnboarding(storage, state) {
  try { storage.setItem(ONBOARD_KEY, JSON.stringify({ done: !!state.done, field: state.field || null, level: state.level || null })); } catch (e) { /* private mode: it just asks again next time */ }
}

/* ---------------------------------------------------------------- the pictures (no photos: the app draws its own line art) */

const NAV_ICON = {
  home: '<path d="M4 11l8-7 8 7v9h-5v-6H9v6H4z"/>', projects: '<path d="M3 7h7l2 2h9v10H3z"/>',
  templates: '<path d="M4 5h6v6H4zM14 5h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z"/>', credits: '<circle cx="12" cy="12" r="8"/><path d="M12 8v8M9.5 10.5h4a1.5 1.5 0 010 3h-3a1.5 1.5 0 000 3h4"/>',
};
const icon = (id) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${NAV_ICON[id]}</svg>`;

/* ---------------------------------------------------------------- the HTML */

/* data: {now: Date, identity, onboarding: {done, field, level}, tiers: [{id, label, on, usable, meta}], chats, typed, thumb(shape), esc} */
export function homeHtml(data) {
  const esc = data.esc, ob = data.onboarding || { done: false, field: null, level: null };
  const name = firstName(data.identity);
  const hello = greeting(data.now) + (name ? ", " + name : "") + ".";
  const examples = examplesFor(ob.field);
  const recent = recentProjects(data.chats, data.now.getTime(), 3);

  const onboarding = ob.done ? "" :
    `<section class="home-card home-onb" aria-label="Getting started"><div class="home-onb-top"><b>Welcome. Two quick questions.</b><button type="button" class="home-link" data-onb-done>Skip</button></div>` +
    `<p class="home-q">What do you want to make?</p><div class="home-chips">${FIELDS.map((f) => `<button type="button" class="chip${ob.field === f.id ? " on" : ""}" aria-pressed="${ob.field === f.id}" data-onb-field="${f.id}">${esc(f.label)}</button>`).join("")}</div>` +
    `<p class="home-q">How familiar are you with CAD?</p><div class="home-chips">${LEVELS.map((l) => `<button type="button" class="chip${ob.level === l.id ? " on" : ""}" aria-pressed="${ob.level === l.id}" data-onb-level="${l.id}">${esc(l.label)}</button>`).join("")}</div>` +
    `<div class="home-onb-foot"><button type="button" class="btn btn-primary btn-sm" data-onb-done>Done</button></div></section>`;

  const tiers = (data.tiers || []).length ?
    `<div class="home-tiers" role="radiogroup" aria-label="AI for this design"><span class="home-tiers-lbl">AI</span>${data.tiers.map((t) =>
      `<button type="button" role="radio" aria-checked="${!!t.on}" class="chip${t.on ? " on" : ""}${t.usable ? "" : " off"}" data-home-tier="${attr(esc, t.id)}"${t.usable ? "" : ' aria-disabled="true"'}>${esc(t.label)}${t.meta ? `<small> ${esc(t.meta)}</small>` : ""}</button>`).join("")}</div>` : "";

  const hint = ob.level && LEVEL_HINT[ob.level] ? `<p class="home-hint">${esc(LEVEL_HINT[ob.level])}</p>` : "";

  const cards = examples.map(([t, p, shape, cat]) =>
    `<button type="button" class="home-ex" data-say="${attr(esc, p)}"><span class="home-thumb" aria-hidden="true">${data.thumb(shape)}</span><b>${esc(t)}</b><small>${esc(cat)}</small></button>`).join("");

  const fields = FIELDS.map((f) => `<button type="button" class="chip${ob.field === f.id ? " on" : ""}" data-home-seed="${attr(esc, f.seed)}">${esc(f.label)}</button>`).join("");

  const list = recent.length ?
    recent.map((r) => `<button type="button" class="home-recent" data-home-open="${attr(esc, r.id)}"><span class="home-thumb sm" aria-hidden="true">${data.thumb(r.shape)}</span><span class="home-recent-t"><b>${esc(r.title)}</b><small>${esc(r.kind)} &middot; ${esc(r.when)}</small></span><svg class="icon chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg></button>`).join("") :
    `<p class="home-empty">Your designs will show up here. Start one above.</p>`;

  const nav = `<nav class="home-nav" aria-label="Workspace">${NAV.map((n) => `<button type="button" class="${n.id === "home" ? "on" : ""}" data-home-nav="${n.id}"${n.id === "home" ? ' aria-current="page"' : ""}>${icon(n.id)}<span>${esc(n.label)}</span></button>`).join("")}</nav>`;

  return `<section class="home" aria-label="Home">` +
    `<p class="home-eyebrow">Your engineering workspace</p><h1>${esc(hello)}</h1><p class="home-sub">What are we engineering today?</p>` +
    onboarding +
    `<section class="home-card home-prompt" aria-label="Start a design"><label class="home-q" for="homeInput">What would you like to design?</label>` +
    `<textarea id="homeInput" rows="3" maxlength="4000" placeholder="Describe your idea in plain English. Include sizes, material and what it should do..." aria-label="Describe your design">${esc(data.typed || "")}</textarea>` +
    tiers + hint +
    `<div class="home-prompt-row"><button type="button" class="chip" data-home-attach>Attach a file</button><button type="button" class="btn btn-primary" data-home-send>Start designing</button></div>` +
    `<p class="home-fine">Previews and changes are free. Generate the full files when you are ready. Check dimensions before you manufacture.</p></section>` +
    `<div class="home-head"><h2>Start with an example</h2></div><div class="home-grid">${cards}</div>` +
    `<div class="home-head"><h2>What are you making?</h2></div><div class="home-chips">${fields}</div>` +
    `<div class="home-head"><h2>Recent projects</h2>${recent.length ? '<button type="button" class="home-link" data-home-nav="projects">View all</button>' : ""}</div><div class="home-list">${list}</div>` +
    nav + `</section>`;
}

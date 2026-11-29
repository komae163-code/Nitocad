# NitoCAD Workspace: frontend changes

Built on the updated frontend you uploaded (the "Workspace" naming). Frontend only: no backend files change.

## What is new

| Where | What |
|---|---|
| **Home** (`home.js`, wired into `studio.js`) | The first screen after sign-in and for every new design: a greeting, a prominent prompt box with the app's own AI choices (Standard, Expert, ...), starter examples, "what are you making" chips, your real recent designs with date and picture, and a bottom nav (Home, Projects, Templates, Plans) on phones. First visit shows two quick welcome questions (what to make, CAD experience), kept on the device, which personalise the examples and a hint. The composer returns as soon as a conversation starts. An idea typed on the landing page shows up in Home's prompt. |
| **Engineering state** (`inspector.js`) | A summary at the top of a part's Specs tab built only from what the app really holds: the version, whether files are generated, the requirements (met / broken / not measured) and the manufacturability checks run. It says "Not checked", "Partly checked", "Meets what was checked", "Review" or "Problem found", never "valid" or "certified". |
| **Design search** | A search box in the menu once you have five or more designs. |
| **Stress analysis tool** (`analysis.html`, `analysis.js`, `analysis-core.js`) | Upload a STEP file, choose fixed faces and loads, run a stress and movement check or a "where can material go" run, and see the result in 3D. Needs the FEA backend routes. |
| **Learn** (`learn.html`) | Seven short lessons that match what the app does, each with a "Try it in the Workspace" button that hands a prompt to Home. |
| **Pricing** | One plain line explaining why the buttons are off when no paid plan can be bought. |

Home and Specs use only data the app already has. There is no invented credit balance, and provider names stay hidden as before.

## Apply

From the folder that contains `frontend/`:
```
cp -r <pack>/frontend/* frontend/          # home.js inspector.js analysis* learn.html
patch -p0 < <pack>/patches/studio.js.diff
patch -p0 < <pack>/patches/studio.html.diff
patch -p0 < <pack>/patches/studio.css.diff
patch -p0 < <pack>/patches/pricing.html.diff
cp -r <pack>/tests/* tests/                # node tests, see below
node --test tests/*.test.mjs               # Node 22 or newer
```
The patches were made against the frontend zip you uploaded. If your files have moved on, the changes are small and listed in the diffs.

## Verified here

78 node tests, including a harness that boots the **real `studio.js`** in a fake page with demo mode: Home renders, the AI choices come from the app's own list, empty-prompt handling, onboarding choices saved and applied, seeds, nav, attach, send (Home gives way to the conversation), New design returns to Home, recent designs listed and opened through the menu's own handler, the Specs tab opens with the Engineering state first, menu search, and the landing-page handoff. Pure modules are tested on their own (greeting, names, dates, recent list, escaping of every outside string, onboarding storage including corrupt values, every state of the summary).

## Not verified (no browser here)

How it looks and feels. In particular: layout at phone widths and the sticky bottom nav together with the browser's own bars, the real 3D drawing in the stress tool, the keyboard behaviour of the Home prompt on real phones, and contrast in light theme. The fake page models only what the scripts use, so a browser-only quirk would not show in these tests. Open it on a phone and a desktop and tell me what looks off.

## Not built (and why)

Guided vs Professional modes, a feature tree, and a drawings workspace: they need decisions about what the engine can actually supply, and the mock-up's examples (model tree, "kernel" status) were illustrative. The public landing page redesign and the Learn images were left alone. Credits shown in the mock-up were not copied because the app's meter and plans work differently.

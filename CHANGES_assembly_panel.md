# Assembly panel

A Parts button in the viewer tools (list icon, under Section and Explode) opens a panel for assemblies built from separate parts.

## What it does
- Parts tree: follows what each part is mated to when the assembly has mates (housing, then the bearings on it, then the shaft), and is a flat list otherwise.
- Eye button per part shows or hides it. The number button on a part with parts on it hides or shows that whole branch. Show all brings everything back.
- Click a part in the list or in the 3D view to select it. It gets a blue tint and its material and name show in the card under the list. Clicking it again, or empty space, lets go.
- Ghost (on by default): while a part is selected, every other part goes see-through so you can see it inside the assembly. A click passes through ghosted parts to the part behind, so a bearing inside a housing can be picked without hiding the housing.
- Isolate hides everything except the selected part. Isolate again brings everything back.
- Each part is drawn with the finish its material gives (same table as the GLB: blue painted cast iron is blue, a seal is black rubber). A swatch in the list shows it.
- The Explode slider still works and works together with the panel.

## Files
- `frontend/assembly-panel.js` (new): tree, state changes, ghost and pick logic and the markup, with no DOM or three.js. `tests/assembly-panel.test.mjs`.
- `frontend/studio.js`: the panel controller (`apOpen`, `apApply`, `apPick`), per-part materials in `explodeSetupReal`, and `explodeApply` keeps the separate parts showing while the panel is open.
- `frontend/studio.html`, `studio.css`: the button and the panel.
- `explode_mesh.attach_materials`, called from `vehicle_api._explode_mesh`: the explode JSON now carries each part's `material`. `tests/test_explode_materials.py`.
- `tests/assembly-panel-wiring.test.mjs`: checks the ids, imports, actions and styles agree.

## Not tested
- Nothing here ran in a browser. The logic in `assembly-panel.js` is tested with node. The three.js side (ray picking, ghost materials, the tint) and the layout on a phone need a look on a real screen.
- Only assemblies the server can explode into separate parts get the panel (a placed parts list, with the CAD kernel on the server). Anything else says so in a message.
- The list is not searchable and has no drag to reorder.
- The explode directions come from the server as before. Parts of the same kind (the two bearings) are the server's call.

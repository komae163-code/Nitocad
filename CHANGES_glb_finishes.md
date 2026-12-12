# Finishes in the GLB, one table for the GLB and the viewer

## What changed
- `finishes.py` (new): one table that maps a material or finish description to a look (colour, metalness, roughness). New finishes beyond the old viewer list: chrome, zinc, cast iron, rubber and seals, black plastic, and paint in blue, red, yellow, green, orange, white and black. A paint word wins over the metal under it ("blue painted steel" is blue).
- `mesh_formats.write_glb(..., materials={part name: material text})`: each part gets the glTF PBR material for its finish, one material per finish (not per part). Base colours are written in linear space as glTF expects. With no `materials` the file is unchanged: one neutral grey material.
- `exporters.export_glb` and `export_all` take `part_materials`. A single part uses its `material`.
- `cad_generator`: assembly exports pass each part's material from the parts list. Re-exporting a stored assembly as GLB now builds the parts list too, so old jobs get finishes.
- `frontend/viewer-look.js`: its FINISHES table is generated from `finishes.py` by `python tools/sync_viewer_finishes.py`. Do not edit that block by hand. `--check` exits 1 if it is out of date.
- Tests: `tests/test_finishes.py` (finish choice, linear colour, viewer and GLB use the same table, no drift, per-part materials in the GLB).

## Not done
- Interface-driven assemblies (`_resolve_and_build_assembly`) do not carry a material per part yet, so their GLB keeps the neutral grey.
- Not run here: tests that need CadQuery (`export_glb` on a real shape). The GLB writer itself ran with real numbers.
- Finishes are looks, not engineering data. Density and strength stay in `materials.py`.

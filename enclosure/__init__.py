"""
Electronics enclosure generator for NitoCAD: pick a dev board, get a case and lid sized to it, with port cutouts,
PCB standoffs, lid screw bosses, vents and custom cutouts.

  boards.py   board library (21 boards, from boards.json)
  layout.py   pure-Python resolver: parameters -> every cutout, post, boss and vent as explicit numbers (no CadQuery)
  cad_templates/enclosure.py then turns that layout into solids.

Ported from zapim (MIT, (c) 2026 Kaitane Kircher): the board data and the layout rules in lib/enclosure/.
See enclosure/NOTICE.md.
"""

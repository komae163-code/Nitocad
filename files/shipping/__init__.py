"""
Shipping-crate study for NitoCAD: drop in a machine (a mesh, a STEP file, or just its three dimensions plus its mass) and
get a crate pre-design, a gauge verdict per orientation, and a cost and lead time for each.

  units.py       unit inference with a plausibility window (never a silent guess)
  footprint.py   oriented footprint: 2-D convex hull plus a rotation sweep that minimises WIDTH, then three poses
  assumptions.py crate-making rules of thumb and tables, all listed so a crate maker can argue with them
  crate.py       crate sizing, tare and gross mass, and the crate as a list of boxes
  gauges.py      transport gauges, indicative price grid, verdicts and costs
  study.py       the whole study across the poses, with the "nothing to arbitrate" rule
  meshio.py      read vertices from a mesh or STEP file

Ported from AutoCrate (MIT, (c) 2026 Yacine Ourtanane). See shipping/NOTICE.md.
"""

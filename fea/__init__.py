"""
Finite-element analysis and topology optimization for NitoCAD.

  mesh.py       STEP -> tetrahedral mesh (gmsh), region selection, consistent load distribution
  calculix.py   CalculiX deck, run and result checks (first- or second-order tetrahedra)
  topology.py   bounded BESO topology optimization driven by repeated CalculiX runs
  service.py    request -> mesh -> solve -> JSON result
  jobs.py       background runs with progress and cancel

Parts of the meshing, solver wrapper and BESO loop are ported from BeaverFlow Lite
(MIT, (c) 2026 Shawn L. Kiser). See fea/NOTICE.md.
"""

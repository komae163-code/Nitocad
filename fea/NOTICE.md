# Third-party code

`fea/mesh.py`, `fea/calculix.py` and `fea/topology.py` are ported from **BeaverFlow Lite**
(`solver/shared/mesh.py`, `solver/shared/calculix.py`, `solver/beso/run_topology.py`).

    MIT License
    Copyright (c) 2026 Shawn L. Kiser

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
    associated documentation files (the "Software"), to deal in the Software without restriction, including
    without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
    following conditions:

    The above copyright notice and this permission notice shall be included in all copies or substantial
    portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
    LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
    EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
    IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
    USE OR OTHER DEALINGS IN THE SOFTWARE.

Changes made here are listed at the top of each module.

# Runtime tools (not bundled)

* **CalculiX** (`ccx`), GPL: run as a separate process only, never linked or copied.
* **gmsh**, GPL: used through its Python module (`pip install gmsh`). Check that this use fits your distribution plans
  before shipping NitoCAD as a downloadable desktop product; running it on your own server is not distribution.

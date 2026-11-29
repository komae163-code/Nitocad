# Third-party code

The footprint method, crate sizing rules, gauge table, verdict logic and study rules in `shipping/` are ported from
**AutoCrate** (`src/geometrie/`, `src/moteur/`, `src/domain/`, `src/engine/caisse.ts`).

    MIT License
    Copyright (c) 2026 Yacine Ourtanane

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

(Text and copyright line copied from AutoCrate's LICENSE file.)

The price grid and lead times are AutoCrate's, written for a French road and sea freight context in euros. They are
indicative and meant to be replaced with your own quotes: every study accepts overrides (see docs/SHIPPING_PACK.md).

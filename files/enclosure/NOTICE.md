# Third-party code and data

`enclosure/boards.json` (board dimensions, mounting holes and port positions) and the layout rules in
`enclosure/layout.py` are ported from **zapim** (`lib/enclosure/boards.ts` and `config.ts`).

    MIT License
    Copyright (c) 2026 Kaitane Kircher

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

(Text copied from zapim's LICENSE file; the copyright line is the one in that file.)

The board data is best effort from published mechanical drawings, as zapim says. Always check the generated
cutouts against your actual board (a fit-test print of one wall is cheap) before printing a full case.

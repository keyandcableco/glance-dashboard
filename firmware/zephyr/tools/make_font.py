#!/usr/bin/env python3
"""Make app/src/font5x8.h from the X11 misc-fixed 5x8 font ("Public domain font. Share and
enjoy.", font-misc-misc), printable ASCII 32..126, for the clock's 32x8 text matrix.

usage: /usr/bin/python3 tools/make_font.py [/usr/share/fonts/X11/misc/5x8.pcf.gz]
Each glyph is 5 columns, bit 0 = the top row, 8 rows (7 above the baseline, 1 below).
"""
import gzip
import io
import sys
from pathlib import Path

from PIL import PcfFontFile

src = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/X11/misc/5x8.pcf.gz"
font = PcfFontFile.PcfFontFile(io.BytesIO(gzip.open(src).read()))
rows = []
for code in range(32, 127):
    _, (x0, y0, x1, y1), (sx0, sy0, sx1, sy1), im = font.glyph[code]
    cols = [0] * 5
    for y in range(sy1 - sy0):
        for x in range(sx1 - sx0):
            if im.getpixel((sx0 + x, sy0 + y)):
                cx, cy = x0 + x, y0 + y + 7          # 7 rows above the baseline
                if 0 <= cx < 5 and 0 <= cy < 8:
                    cols[cx] |= 1 << cy
    ch = chr(code)
    note = {"\\": "backslash", "'": "quote"}.get(ch, ch)
    rows.append("\t{" + ", ".join(f"0x{c:02x}" for c in cols) + "},  /* " + note + " */")
out = Path(__file__).resolve().parent.parent / "app/src/font5x8.h"
out.write_text("""#pragma once
/* Made by tools/make_font.py from the X11 misc-fixed 5x8 font (public domain): ASCII 32..126,
 * 5 columns each, bit 0 = top row. */
#include <stdint.h>

static const uint8_t font5x8[95][5] = {
""" + "\n".join(rows) + "\n};\n")
print(f"wrote {out}")

#!/usr/bin/env python3
"""Make app/src/ringfont.h from the bridge's 3x4 ring font (ringwords.FONT in ~/glance-clock), for words
round the clock's four rings: a glyph's rows are the rings, outer (top row) to inner.

usage: ~/glance-clock/.venv/bin/python tools/make_ringfont.py   (the bridge's venv: ringwords imports it)
Each glyph: its width (1..5 columns), then 5 columns, bit 0 = the top row (the outer ring). Index: ASCII
32..95 (lower case is drawn as upper case); '~' stands for the heart (ringwords' "<3").
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from ringwords import FONT  # noqa: E402

rows = []
for code in range(32, 96):
    ch = chr(code)
    glyph = FONT.get(ch)
    if glyph is None:
        rows.append("\t{0, {0, 0, 0, 0, 0}},  /* " + ("backslash" if ch == "\\" else ch) + ": not in the font */")
        continue
    width = len(glyph[0])
    cols = [sum(1 << r for r in range(4) if glyph[r][c] == "#") for c in range(width)] + [0] * (5 - width)
    rows.append(f"\t{{{width}, {{" + ", ".join(f"0x{c:x}" for c in cols) + "}},  /* " + ch + " */")
heart = FONT["<3"]
hcols = [sum(1 << r for r in range(4) if heart[r][c] == "#") for c in range(5)]
out = Path(__file__).resolve().parent.parent / "app/src/ringfont.h"
out.write_text(f"""/* Made by tools/make_ringfont.py from ringwords.FONT: the 3x4 ring font, ASCII 32..95. */
#ifndef RINGFONT_H
#define RINGFONT_H
#include <stdint.h>

struct ring_glyph {{
\tuint8_t width;
\tuint8_t cols[5];      /* bit 0 = the top row (the outer ring) */
}};

static const struct ring_glyph ring_font[64] = {{
{chr(10).join(rows)}
}};

static const struct ring_glyph ring_heart = {{5, {{{", ".join(f"0x{c:x}" for c in hcols)}}}}};

#endif
""")
print(f"wrote {out}")

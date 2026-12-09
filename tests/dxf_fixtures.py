"""Synthetic structural DXF drawings for the converter tests (built with ezdxf).

Plan (metres, $INSUNITS = 6):

    columns 0.4 x 0.4 at (0,0) (6,0) (0,5) (6,5) (12,5); circle d=0.5 at (12,0)
    beams 0.30 wide, drawn by their two face lines:
      y=0   : continuous lines from x=0 to x=12 (passes through column (6,0))
      y=5   : face-to-face pieces 0.2..5.8 and 6.2..11.8
      x=0, x=6, x=12 : face-to-face 0.2..4.8 (x=12 bottom end stops at circle face)
    text "30/60" lying on beam y=5 (first bay) -> depth 0.60; others default
    plus noise layers (dimensions, text) that must be ignored
"""

from __future__ import annotations

from pathlib import Path


def frame_plan(path: Path, units: int = 6, scale: float = 1.0) -> Path:
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = units
    msp = doc.modelspace()
    s = lambda *p: tuple(v * scale for v in p)
    h = 0.15

    def box(cx, cy, w=0.4):
        r = w / 2
        msp.add_lwpolyline([s(cx - r, cy - r), s(cx + r, cy - r), s(cx + r, cy + r),
                            s(cx - r, cy + r)], close=True, dxfattribs={"layer": "S-COLS"})

    for c in [(0, 0), (6, 0), (0, 5), (6, 5), (12, 5)]:
        box(*c)
    msp.add_circle(s(12, 0), 0.25 * scale, dxfattribs={"layer": "S-COLS"})

    def faces(a, b, horizontal):
        (x0, y0), (x1, y1) = a, b
        for d in (-h, h):
            if horizontal:
                msp.add_line(s(x0, y0 + d), s(x1, y1 + d), dxfattribs={"layer": "S-BEAM"})
            else:
                msp.add_line(s(x0 + d, y0), s(x1 + d, y1), dxfattribs={"layer": "S-BEAM"})

    faces((0, 0), (12, 0), True)
    faces((0.2, 5), (5.8, 5), True)
    faces((6.2, 5), (11.8, 5), True)
    for x in (0, 6):
        faces((x, 0.2), (x, 4.8), False)
    faces((12, 0.25), (12, 4.8), False)
    msp.add_text("30/60", height=0.12 * scale,
                 dxfattribs={"layer": "S-BEAM", "insert": s(2.5, 4.95)})
    msp.add_line(s(0, -1), s(12, -1), dxfattribs={"layer": "A-DIMS"})
    msp.add_text("12000", height=0.2 * scale, dxfattribs={"layer": "A-DIMS", "insert": s(6, -1.2)})
    doc.saveas(path)
    return path


def rotated_and_irregular_columns(path: Path) -> Path:
    import math

    import ezdxf

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6
    msp = doc.modelspace()
    a = math.radians(30)
    w, d = 0.6, 0.3                                   # side along 30 deg = 0.6
    ux, uy, vx, vy = math.cos(a), math.sin(a), -math.sin(a), math.cos(a)
    pts = [(-w / 2 * ux - d / 2 * vx, -w / 2 * uy - d / 2 * vy),
           (w / 2 * ux - d / 2 * vx, w / 2 * uy - d / 2 * vy),
           (w / 2 * ux + d / 2 * vx, w / 2 * uy + d / 2 * vy),
           (-w / 2 * ux + d / 2 * vx, -w / 2 * uy + d / 2 * vy)]
    msp.add_lwpolyline([(x + 3, y + 3) for x, y in pts], close=True, dxfattribs={"layer": "COLUMNS"})
    msp.add_lwpolyline([(0, 0), (0.6, 0), (0.6, 0.2), (0.2, 0.2), (0.2, 0.6), (0, 0.6)],
                       close=True, dxfattribs={"layer": "COLUMNS"})
    doc.saveas(path)
    return path

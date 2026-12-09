"""DXF geometry extraction for the DXF → STRAP converter.

Produces flat, layer-tagged primitives (segments, closed polygons, circles,
texts) in drawing units. Two backends give the same result:

* **ezdxf** (preferred): full DXF support — block INSERTs (exploded with their
  transforms), arcs, bulged polylines, splines approximated, all versions.
* **built-in tag reader** (fallback): for files ezdxf rejects. Real CAD
  exporters write minimal R12 files that even ezdxf's recover mode refuses
  (e.g. LWPOLYLINE without subclass markers). Handles LINE, LWPOLYLINE (with
  bulges), POLYLINE/VERTEX, CIRCLE, ARC, TEXT, MTEXT and INSERT of blocks.

DWG is a binary format; it is converted to DXF with the ODA File Converter when
installed (via ``ezdxf.addons.odafc``), otherwise a clear error is returned.

File contents are treated as data only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

#: $INSUNITS code -> metres per drawing unit.
INSUNITS_TO_M: dict[int, float] = {
    1: 0.0254, 2: 0.3048, 3: 1609.344, 4: 0.001, 5: 0.01, 6: 1.0, 7: 1000.0,
    8: 2.54e-8, 9: 2.54e-5, 10: 0.9144, 14: 0.1, 15: 10.0, 16: 100.0,
}
UNIT_NAMES = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}

ARC_SEGMENT_DEG = 15.0      # arc approximation step
MAX_BLOCK_DEPTH = 8

Point = tuple[float, float]


@dataclass
class Text:
    text: str
    at: Point
    height: float
    angle_deg: float
    layer: str


@dataclass
class Drawing:
    source: str
    backend: str
    insunits: int | None = None
    segments: dict[str, list[tuple[Point, Point]]] = field(default_factory=dict)
    polygons: dict[str, list[list[Point]]] = field(default_factory=dict)   # closed shapes
    circles: dict[str, list[tuple[Point, float]]] = field(default_factory=dict)
    texts: list[Text] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def layers(self) -> list[str]:
        names = set(self.segments) | set(self.polygons) | set(self.circles)
        names |= {t.layer for t in self.texts}
        return sorted(names)

    def metres_per_unit(self) -> float | None:
        return INSUNITS_TO_M.get(self.insunits or 0)

    def extent(self) -> tuple[float, float, float, float] | None:
        pts = [p for segs in self.segments.values() for s in segs for p in s]
        pts += [p for polys in self.polygons.values() for poly in polys for p in poly]
        pts += [c for circs in self.circles.values() for c, _ in circs]
        if not pts:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def summary(self) -> dict:
        ext = self.extent()
        return {
            "source": self.source, "backend": self.backend, "insunits": self.insunits,
            "metres_per_unit": self.metres_per_unit(),
            "extent": None if ext is None else {"min": ext[:2], "max": ext[2:],
                                                "width": ext[2] - ext[0],
                                                "height": ext[3] - ext[1]},
            "layers": {name: {"segments": len(self.segments.get(name, [])),
                              "closed_shapes": len(self.polygons.get(name, [])),
                              "circles": len(self.circles.get(name, [])),
                              "texts": sum(1 for t in self.texts if t.layer == name)}
                       for name in self.layers},
            "warnings": self.warnings,
        }

    # --- builders used by both backends -------------------------------------
    def add_segment(self, layer: str, a: Point, b: Point) -> None:
        a, b = _pt(a), _pt(b)
        if math.dist(a, b) > 1e-9:
            self.segments.setdefault(layer, []).append((a, b))

    def add_path(self, layer: str, pts: list[Point], closed: bool) -> None:
        pts = [_pt(p) for p in pts]
        pts = [p for i, p in enumerate(pts) if i == 0 or math.dist(p, pts[i - 1]) > 1e-9]
        if closed and len(pts) > 1 and math.dist(pts[0], pts[-1]) <= 1e-9:
            pts = pts[:-1]
        if closed and len(pts) >= 3:
            self.polygons.setdefault(layer, []).append(pts)
        for a, b in zip(pts, pts[1:] + ([pts[0]] if closed else [])):
            self.add_segment(layer, a, b)


def _pt(p) -> Point:
    """Plain Python floats (ezdxf may return numpy scalars)."""
    return float(p[0]), float(p[1])


# --- geometry helpers ----------------------------------------------------------
def arc_points(center: Point, r: float, start_deg: float, end_deg: float) -> list[Point]:
    sweep = (end_deg - start_deg) % 360 or 360.0
    n = max(1, math.ceil(sweep / ARC_SEGMENT_DEG))
    return [(center[0] + r * math.cos(math.radians(start_deg + sweep * k / n)),
             center[1] + r * math.sin(math.radians(start_deg + sweep * k / n)))
            for k in range(n + 1)]


def bulge_points(a: Point, b: Point, bulge: float) -> list[Point]:
    """Points along a bulged polyline segment from a to b (excluding a)."""
    if abs(bulge) < 1e-12:
        return [b]
    chord = math.dist(a, b)
    theta = 4 * math.atan(bulge)                     # included angle (signed)
    r = chord / (2 * math.sin(abs(theta) / 2))
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    d = math.sqrt(max(r * r - (chord / 2) ** 2, 0.0))
    ux, uy = (b[0] - a[0]) / chord, (b[1] - a[1]) / chord
    side = 1 if (bulge > 0) == (abs(theta) < math.pi) else -1
    cx, cy = mx - side * uy * d, my + side * ux * d
    a0 = math.degrees(math.atan2(a[1] - cy, a[0] - cx))
    a1 = math.degrees(math.atan2(b[1] - cy, b[0] - cx))
    pts = arc_points((cx, cy), r, a0, a1) if bulge > 0 else arc_points((cx, cy), r, a1, a0)[::-1]
    return pts[1:]


# --- ezdxf backend -----------------------------------------------------------
def _read_with_ezdxf(path: Path) -> Drawing:
    import ezdxf  # optional dependency
    from ezdxf import recover

    try:
        doc = ezdxf.readfile(str(path))
    except ezdxf.DXFStructureError:
        doc, _ = recover.readfile(str(path))
    dwg = Drawing(source=str(path), backend="ezdxf",
                  insunits=int(doc.header.get("$INSUNITS", 0)) or None)

    def handle(e, depth: int) -> None:
        kind, layer = e.dxftype(), e.dxf.get("layer", "0")
        if kind == "INSERT":
            if depth >= MAX_BLOCK_DEPTH:
                dwg.warnings.append("block nesting too deep; skipped")
                return
            for sub in e.virtual_entities():
                if sub.dxf.get("layer", "0") == "0":     # BYBLOCK layer convention
                    sub.dxf.layer = layer
                handle(sub, depth + 1)
        elif kind == "LINE":
            dwg.add_segment(layer, tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2])
        elif kind == "LWPOLYLINE":
            xyb = list(e.get_points("xyb"))
            pts = _bulged([(x, y) for x, y, _ in xyb], [b for *_, b in xyb], bool(e.closed))
            dwg.add_path(layer, pts, bool(e.closed))
        elif kind == "POLYLINE":
            if e.is_poly_face_mesh or e.is_polygon_mesh:
                dwg.warnings.append("polyface/polygon mesh skipped")
                return
            verts = list(e.vertices)
            pts = _bulged([tuple(v.dxf.location)[:2] for v in verts],
                          [v.dxf.get("bulge", 0.0) for v in verts], bool(e.is_closed))
            dwg.add_path(layer, pts, bool(e.is_closed))
        elif kind == "CIRCLE":
            dwg.circles.setdefault(layer, []).append((_pt(e.dxf.center), float(e.dxf.radius)))
        elif kind == "ARC":
            pts = arc_points(_pt(e.dxf.center), float(e.dxf.radius),
                             e.dxf.start_angle, e.dxf.end_angle)
            dwg.add_path(layer, pts, False)
        elif kind in ("SPLINE", "ELLIPSE"):
            dwg.add_path(layer, [tuple(v)[:2] for v in e.flattening(0.01)], False)
        elif kind == "TEXT":
            dwg.texts.append(Text(e.dxf.text, _pt(e.dxf.insert), float(e.dxf.get("height", 1.0)),
                                  float(e.dxf.get("rotation", 0.0)), layer))
        elif kind == "MTEXT":
            dwg.texts.append(Text(e.plain_text(), _pt(e.dxf.insert),
                                  float(e.dxf.get("char_height", 1.0)), float(e.get_rotation()), layer))

    for entity in doc.modelspace():
        handle(entity, 0)
    return dwg


# --- built-in tag reader ------------------------------------------------------
def _tags(path: Path):
    lines = path.read_bytes().decode("latin-1").splitlines()
    i = 0
    while i + 1 < len(lines):
        code = lines[i].strip()
        value = lines[i + 1].strip()
        i += 2
        try:
            yield int(code), value
        except ValueError:
            i -= 1


def _group(tags) -> list[list[tuple[int, str]]]:
    """Split the tag stream into records starting at each code-0 tag."""
    records: list[list[tuple[int, str]]] = []
    for code, value in tags:
        if code == 0:
            records.append([(0, value)])
        elif records:
            records[-1].append((code, value))
    return records


def _f(rec, code, default=0.0) -> float:
    for c, v in rec:
        if c == code:
            try:
                return float(v)
            except ValueError:
                return default
    return default


def _s(rec, code, default="") -> str:
    for c, v in rec:
        if c == code:
            return v
    return default


def _read_with_tags(path: Path) -> Drawing:
    records = _group(_tags(path))
    dwg = Drawing(source=str(path), backend="builtin")
    # header $INSUNITS
    for _k, rec in enumerate(records):
        for j, (c, v) in enumerate(rec):
            if c == 9 and v == "$INSUNITS" and j + 1 < len(rec):
                try:
                    dwg.insunits = int(rec[j + 1][1]) or None
                except ValueError:
                    pass
    # sections
    blocks: dict[str, tuple[Point, list]] = {}
    entities: list = []
    section, block_name, block_base, block_recs = None, None, (0.0, 0.0), []
    for rec in records:
        kind = rec[0][1]
        if kind == "SECTION":
            section = _s(rec, 2)
            continue
        if kind == "ENDSEC":
            section = None
            continue
        if section == "BLOCKS":
            if kind == "BLOCK":
                block_name, block_base, block_recs = _s(rec, 2), (_f(rec, 10), _f(rec, 20)), []
            elif kind == "ENDBLK":
                if block_name:
                    blocks[block_name] = (block_base, block_recs)
                block_name = None
            elif block_name is not None:
                block_recs.append(rec)
        elif section == "ENTITIES":
            entities.append(rec)

    def emit(recs, xf: Affine, depth: int, parent_layer: str | None) -> None:
        i = 0
        while i < len(recs):
            rec = recs[i]
            kind = rec[0][1]
            layer = _s(rec, 8, "0")
            if layer == "0" and parent_layer:
                layer = parent_layer
            if kind == "LINE":
                dwg.add_segment(layer, xf((_f(rec, 10), _f(rec, 20))),
                                xf((_f(rec, 11), _f(rec, 21))))
            elif kind == "LWPOLYLINE":
                verts, bulges = [], []
                for c, v in rec:
                    if c == 10:
                        verts.append([float(v), 0.0])
                        bulges.append(0.0)
                    elif c == 20 and verts:
                        verts[-1][1] = float(v)
                    elif c == 42 and bulges:
                        bulges[-1] = float(v)
                closed = int(_f(rec, 70)) & 1 == 1
                pts = _bulged([tuple(v) for v in verts], bulges, closed)
                dwg.add_path(layer, [xf(p) for p in pts], closed)
            elif kind == "POLYLINE":
                closed = int(_f(rec, 70)) & 1 == 1
                verts, bulges = [], []
                i += 1
                while i < len(recs) and recs[i][0][1] == "VERTEX":
                    verts.append((_f(recs[i], 10), _f(recs[i], 20)))
                    bulges.append(_f(recs[i], 42))
                    i += 1
                pts = _bulged(verts, bulges, closed)
                dwg.add_path(layer, [xf(p) for p in pts], closed)
                continue                                    # i is at SEQEND / next
            elif kind == "CIRCLE":
                dwg.circles.setdefault(layer, []).append(
                    (xf((_f(rec, 10), _f(rec, 20))), _f(rec, 40) * xf.scale))
            elif kind == "ARC":
                pts = arc_points((_f(rec, 10), _f(rec, 20)), _f(rec, 40), _f(rec, 50), _f(rec, 51))
                dwg.add_path(layer, [xf(p) for p in pts], False)
            elif kind in ("TEXT", "MTEXT"):
                text = "".join(v for c, v in rec if c in (3, 1))
                dwg.texts.append(Text(text, xf((_f(rec, 10), _f(rec, 20))),
                                      _f(rec, 40, 1.0) * xf.scale, _f(rec, 50) + xf.rotation,
                                      layer))
            elif kind == "INSERT":
                name = _s(rec, 2)
                if name in blocks and depth < MAX_BLOCK_DEPTH:
                    base, sub = blocks[name]
                    local = Affine.insert((_f(rec, 10), _f(rec, 20)), _f(rec, 41, 1.0),
                                          _f(rec, 42, 1.0), _f(rec, 50), base)
                    emit(sub, xf @ local, depth + 1, layer)
                elif name not in blocks:
                    dwg.warnings.append(f"INSERT of unknown block {name!r} skipped")
                else:
                    dwg.warnings.append("block nesting too deep; skipped")
            i += 1

    emit(entities, Affine.identity(), 0, None)
    return dwg


@dataclass(frozen=True)
class Affine:
    """2-D affine map x' = a x + b y + e, y' = c x + d y + f."""

    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    @classmethod
    def identity(cls) -> Affine:
        return cls(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    @classmethod
    def insert(cls, at: Point, sx: float, sy: float, rot_deg: float, base: Point) -> Affine:
        """Block insert: p -> at + R(rot) * S(sx, sy) * (p - base)."""
        cr, sr = math.cos(math.radians(rot_deg)), math.sin(math.radians(rot_deg))
        a, b, c, d = cr * sx, -sr * sy, sr * sx, cr * sy
        return cls(a, b, c, d, at[0] - (a * base[0] + b * base[1]),
                   at[1] - (c * base[0] + d * base[1]))

    def __matmul__(self, o: Affine) -> Affine:
        """self ∘ o (apply o first)."""
        return Affine(self.a * o.a + self.b * o.c, self.a * o.b + self.b * o.d,
                      self.c * o.a + self.d * o.c, self.c * o.b + self.d * o.d,
                      self.a * o.e + self.b * o.f + self.e, self.c * o.e + self.d * o.f + self.f)

    def __call__(self, p: Point) -> Point:
        return self.a * p[0] + self.b * p[1] + self.e, self.c * p[0] + self.d * p[1] + self.f

    @property
    def scale(self) -> float:
        return math.sqrt(abs(self.a * self.d - self.b * self.c))

    @property
    def rotation(self) -> float:
        return math.degrees(math.atan2(self.c, self.a))


def _bulged(verts: list[Point], bulges: list[float], closed: bool) -> list[Point]:
    if not verts:
        return []
    out = [verts[0]]
    n = len(verts)
    for k in range(n if closed else n - 1):
        a, b = verts[k], verts[(k + 1) % n]
        out.extend(bulge_points(a, b, bulges[k] if k < len(bulges) else 0.0))
    return out


# --- entry point -------------------------------------------------------------
def read_drawing(path: Path) -> Drawing:
    """Read a DXF (or DWG via ODA File Converter) into a :class:`Drawing`."""
    suffix = path.suffix.lower()
    if suffix == ".dwg":
        return _read_dwg(path)
    errors = []
    try:
        return _read_with_ezdxf(path)
    except ImportError:
        errors.append("ezdxf not installed")
    except Exception as exc:          # malformed for ezdxf → fall back
        errors.append(f"ezdxf: {type(exc).__name__}: {exc}")
    dwg = _read_with_tags(path)
    dwg.warnings.extend(f"fallback reader used ({e})" for e in errors)
    return dwg


def _read_dwg(path: Path) -> Drawing:
    try:
        from ezdxf.addons import odafc
    except ImportError as exc:
        raise RuntimeError("DWG needs ezdxf + ODA File Converter") from exc
    if not odafc.is_installed():
        raise RuntimeError(
            "DWG is a binary format. Install the free ODA File Converter "
            "(https://www.opendesign.com/guestfiles/oda_file_converter) or save the "
            "drawing as DXF, then retry.")
    doc = odafc.readfile(str(path))
    tmp = path.with_suffix(".from-dwg.dxf")
    doc.saveas(str(tmp))
    try:
        dwg = _read_with_ezdxf(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    dwg.source = str(path)
    dwg.backend = "ezdxf+odafc"
    return dwg

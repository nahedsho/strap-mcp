"""Headless DXF → STRAP model converter, following AutoSTRAP's documented rules.

AutoSTRAP's own conversion is interactive. This module applies the rules its
help documents (``autostrap.chm``) so a layered drawing becomes a STRAP batch
geometry file without the GUI:

* layers are assigned a role: ``beam``, ``wall``, ``column``, ``contour`` or
  ``ignore`` ("New - import a DXF file");
* beams and walls are pairs of **parallel lines** whose spacing lies between a
  minimum and a maximum width ("Setup - General - Dimensions"); the member runs
  along the centre line, its width is the spacing. All beams are rectangular
  (AutoSTRAP's "Identify T beams" = off);
* columns are **closed shapes**: rectangles and circles become computed STRAP
  sections, other shapes direct properties with J = 0, as AutoSTRAP does for
  CROSEC columns ("STRAP model - notes");
* a beam's depth comes from text such as ``20/70`` or ``20x70`` lying on the
  beam: the second number is the depth ("DXF Import - notes");
* **plane model** (one level) = STRAP ``MODEL GRID``: a restraint at every
  column (edge columns at the slab-edge node), supports where beams/slab meet
  wall centre lines ("STRAP model - notes"). Beams are written as STRAP writes
  GRID beams: ``COMP RECT H2 <width> H3 <depth>``, no BETA;
* **space model** (levels): columns and walls run from each level to the level
  below, down to the base where fixed supports are created. One drawing for all
  levels, or one per floor (:func:`build_model` with a level -> plan mapping). Beams BETA 90
  (local x2 vertical, H2 = depth), columns BETA = plan angle; walls are QUAD
  shell elements ``TH <t>``;
* **slabs** (``slab_thickness``): element meshes in "spaces", see
  :mod:`strap_mcp.slabmesh`; element loads ``FX3P GL``;
* **BEAMD**: continuous beams and end supports by the transfer rules
  (:func:`beamd_lines`).

Output: ``/ UNITS KN M`` (or ``/ Units M Ton``), coordinates in metres. What
is not generated is listed in the report's ``not_generated``.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field

from .cros import section_properties
from .dxfgeom import UNIT_NAMES, Drawing
from .geometry import GeometryFile, Joint
from .loads import BeamLoad, GlobalLoad, JointLoad, LoadsFile, Pressure
from .slabmesh import Frame, Mesh, mandatory_grid, mesh_spaces, orientation

ROLES = ("beam", "wall", "column", "contour", "ignore")

_ROLE_HINTS: tuple[tuple[str, re.Pattern], ...] = (
    ("column", re.compile(r"COL|PILLAR|PIER|STUTZ|STÜTZ|POTEAU", re.I)),
    ("wall", re.compile(r"WALL|MUR\b|WAND|SHEAR", re.I)),
    ("beam", re.compile(r"BEAM|GIRDER|JOIST|BALK|POUTRE|\bBM\b", re.I)),
    ("contour", re.compile(r"SLAB|CONTOUR|OUTLINE|EDGE|FLOOR|DECK", re.I)),
)
_NOT_STRUCTURAL = re.compile(
    r"DOOR|GLAZ|WIND|FURN|DIM|ANNO|TEXT|HATCH|GRID|AXIS|TITLE|BAR|REINF|MESH|RESTR", re.I)
_HEIGHT_TEXT = re.compile(r"(\d+(?:[.,]\d+)?)\s*[/xX×*]\s*(\d+(?:[.,]\d+)?)")

Point = tuple[float, float]


def suggest_roles(layers: list[str]) -> dict[str, str]:
    """Guess a role per layer from its name (the user confirms; AutoSTRAP asks too)."""
    out = {}
    for name in layers:
        role = "ignore"
        if not _NOT_STRUCTURAL.search(name):
            for r, pat in _ROLE_HINTS:
                if pat.search(name):
                    role = r
                    break
        out[name] = role
    return out


@dataclass
class Options:
    roles: dict[str, str]
    units: str | None = None                 # override drawing units: mm|cm|m|in|ft
    drawing_scale: float = 1.0               # 1:N drawings (e.g. 100 for a 1:100 sheet)
    model: str = "plane"                     # plane | space
    levels: list[float] = field(default_factory=lambda: [3.0])   # space: elevations (m)
    base: float = 0.0                        # space: base elevation (m)
    beam_width: tuple[float, float] = (0.10, 1.50)     # min/max line spacing (m)
    wall_width: tuple[float, float] = (0.10, 0.60)
    beam_depth: float = 0.50                 # default when no text (m)
    text_units: str = "cm"                   # units of "20/70" texts
    support: str | None = None               # fixed | pinned (default: plane pinned, space fixed)
    wall_node_spacing: float = 1.0           # kept for compatibility (plane walls: see build_model)
    wall_element_size: float = 1.0           # space: wall QUAD size (m)
    snap: float = 0.01                       # node merge tolerance (m)
    material: str = "CONC"
    force_unit: str = "KN"                   # KN | TON - unit of the model and of all loads given
    dead_load: float | None = None           # kN/m on all beams (case DEAD)
    live_load: float | None = None           # kN/m on all beams (case LIVE)
    slab_thickness: float | None = None      # m; None = no slab elements
    slab_element_size: float = 1.0           # m (AutoSTRAP mesh parameter)
    slab_min_size: float = 0.10              # m; smaller spaces are not meshed
    slab_mesh_angle: float = 0.0             # deg; element edges parallel to this direction
    slab_dead: float | None = None           # kN/m2 element load (case DEAD)
    slab_live: float | None = None           # kN/m2 element load (case LIVE)
    slab_load_to: str = "elements"           # elements | beams | beams_x | beams_y (one-way strips)
    point_loads: list[dict] = field(default_factory=list)   # [{x, y, dead?, live?}] kN
    flanged_beams: bool = False              # 3/4 parallel lines -> L/T (AutoSTRAP "Identify T beams")
    flange_max: float = 1.5                  # m, largest flange outstand beyond the web face
    flange_thickness: float | None = None    # m; default = slab_thickness
    column_offsets: bool = False             # space: OFFS so off-centre columns keep their axis
    beam_piece_length: float | None = None   # m; split beams so results exist along spans
    self_weight: bool = False                # DEAD case: SELF X3 -1 on beams, columns, elements

    def validate(self) -> None:
        bad = {k: v for k, v in self.roles.items() if v not in ROLES}
        if bad:
            raise ValueError(f"unknown roles {bad}; use {ROLES}")
        if self.model not in ("plane", "space"):
            raise ValueError("model must be 'plane' or 'space'")
        if self.slab_thickness is not None and not self.slab_thickness > 0:
            raise ValueError("slab_thickness must be positive (metres)")
        if not (self.slab_element_size > 0 and self.slab_min_size >= 0):
            raise ValueError("slab_element_size must be positive, slab_min_size >= 0")
        if self.beam_piece_length is not None and not self.beam_piece_length > 0:
            raise ValueError("beam_piece_length must be positive (metres)")
        if self.force_unit.upper() not in ("KN", "TON"):
            raise ValueError("force_unit must be 'KN' or 'TON'")
        if self.slab_load_to not in ("elements", "beams", "beams_x", "beams_y"):
            raise ValueError("slab_load_to must be 'elements', 'beams' (two-way, STRAP "
                             "distributes) or 'beams_x' / 'beams_y' (one-way strips)")
        if ((self.slab_dead or self.slab_live) and self.slab_thickness is None
                and self.slab_load_to == "elements"):
            raise ValueError("slab_dead/slab_live as element loads need slab_thickness "
                             "(or slab_load_to='beams')")
        for pl in self.point_loads:
            if not isinstance(pl, dict) or "x" not in pl or "y" not in pl:
                raise ValueError("point_loads items are {x, y, dead?, live?} (m, kN)")
        if self.model == "space" and (not self.levels or any(z <= self.base for z in self.levels)):
            raise ValueError("space model needs levels above the base")
        if self.units and self.units not in UNIT_NAMES:
            raise ValueError(f"units must be one of {sorted(UNIT_NAMES)}")
        if not self.drawing_scale > 0:
            raise ValueError("drawing_scale must be positive")
        if self.support not in (None, "fixed", "pinned"):
            raise ValueError("support must be 'fixed' or 'pinned'")
        if self.text_units not in UNIT_NAMES:
            raise ValueError(f"text_units must be one of {sorted(UNIT_NAMES)}")


# --- geometry primitives (metres) ----------------------------------------------
@dataclass
class Member:
    kind: str                     # beam | wall
    a: Point
    b: Point
    width: float
    depth: float | None = None    # beams
    source: str = ""              # layer
    depth_from_text: str | None = None
    flange: tuple[float, float] = (0.0, 0.0)   # flange outstand left/right of the web (m)
    openings: list = field(default_factory=list)  # walls: [{a, b, sill, height, text}]

    @property
    def length(self) -> float:
        return math.dist(self.a, self.b)

    def unit(self) -> Point:
        L = self.length
        return ((self.b[0] - self.a[0]) / L, (self.b[1] - self.a[1]) / L)


@dataclass
class Column:
    center: Point
    shape: str                    # rect | circle | polygon
    dims: dict[str, float]        # rect: a (along angle), b; circle: d
    angle_deg: float = 0.0
    polygon: list[Point] | None = None
    source: str = ""


def _scale_factor(dwg: Drawing, units: str | None, warnings: list[str],
                  drawing_scale: float = 1.0) -> float:
    if units:
        return UNIT_NAMES[units] * drawing_scale
    m = dwg.metres_per_unit()
    ext = dwg.extent()
    if m is None:
        m = 1.0
        warnings.append("drawing has no $INSUNITS; assuming metres (pass units= to override)")
    m *= drawing_scale
    if ext:
        size = max(ext[2] - ext[0], ext[3] - ext[1]) * m
        if not 1.0 <= size <= 5000.0:
            plausible = [name for name, f in UNIT_NAMES.items()
                         if 3.0 <= max(ext[2] - ext[0], ext[3] - ext[1]) * f <= 1000.0]
            warnings.append(
                f"drawing size {size:.3g} m with its declared units looks implausible; "
                f"plausible units: {plausible} (pass units=), or a sheet drawn at 1:N "
                f"(pass drawing_scale=N)")
    return m


def _merge_collinear(segs: list[tuple[Point, Point]], tol: float) -> list[tuple[Point, Point]]:
    """Join collinear segments that overlap or touch (face lines are often split
    where other members meet them)."""
    groups: dict[tuple[float, float], list[tuple[float, float, Point, Point]]] = {}
    for a, b in segs:
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L < tol:
            continue
        ux, uy = dx / L, dy / L
        if ux < -1e-12 or (abs(ux) <= 1e-12 and uy < 0):    # canonical direction
            ux, uy = -ux, -uy
        ang = round(math.degrees(math.atan2(uy, ux)) % 180.0, 2)
        off = round(-uy * a[0] + ux * a[1], 4)               # line's signed offset
        groups.setdefault((ang, off), []).append((ux, uy, a, b))
    out: list[tuple[Point, Point]] = []
    for items in groups.values():
        ux, uy = items[0][0], items[0][1]
        off = -uy * items[0][2][0] + ux * items[0][2][1]
        origin = (-uy * off, ux * off)                       # foot point of the line
        spans = sorted(tuple(sorted(((p[0] - origin[0]) * ux + (p[1] - origin[1]) * uy)
                                    for p in (a, b))) for _, _, a, b in items)
        def at(t: float, o=origin, ux=ux, uy=uy) -> Point:
            return o[0] + ux * t, o[1] + uy * t

        lo, hi = spans[0]
        for t0, t1 in spans[1:]:
            if t0 <= hi + tol:
                hi = max(hi, t1)
            else:
                out.append((at(lo), at(hi)))
                lo, hi = t0, t1
        out.append((at(lo), at(hi)))
    return out


def _near_parallel_pairs(info, wmax: float, angle_tol_deg: float):
    """Index pairs (i < j) that can be parallel within angle_tol and whose line
    offsets differ by at most wmax (+ slack for the angle tolerance).

    Bins directions by 1 degree and sweeps offsets, instead of testing all
    n^2 pairs; the exact tests are repeated by the caller.
    """
    bins: dict[int, list[tuple[float, int]]] = {}
    max_len = max((x[3] for x in info), default=0.0)
    slack = max_len * math.sin(math.radians(angle_tol_deg + 1.0))
    for k, (_a, _b, u, _L) in enumerate(info):
        ang = math.degrees(math.atan2(u[1], u[0])) % 180.0
        bins.setdefault(int(ang) % 180, []).append((ang, k))
    seen: set[tuple[int, int]] = set()
    span = max(1, math.ceil(angle_tol_deg))
    for b0 in list(bins):
        group = [k for d in range(-span, span + 1) for _, k in bins.get((b0 + d) % 180, [])]
        ang0 = math.radians(b0 + 0.5)
        nx, ny = -math.sin(ang0), math.cos(ang0)
        mids = sorted(((info[k][0][0] + info[k][1][0]) / 2 * nx
                       + (info[k][0][1] + info[k][1][1]) / 2 * ny, k) for k in group)
        for x in range(len(mids)):
            off, i = mids[x]
            for y in range(x + 1, len(mids)):
                if mids[y][0] - off > wmax + slack + 1e-9:
                    break
                j = mids[y][1]
                pair = (i, j) if i < j else (j, i)
                if pair not in seen:
                    seen.add(pair)
                    yield pair


def pair_lines(segs: list[tuple[Point, Point]], wmin: float, wmax: float,
               kind: str, layer: str, min_overlap: float = 0.05,
               angle_tol_deg: float = 1.0) -> tuple[list[Member], list[tuple[Point, Point]]]:
    """Centre lines from parallel line pairs; returns (members, unpaired lines).

    Greedy by spacing (closest first) then overlap; a line may pair along several
    disjoint stretches (e.g. an outer face against several inner faces).
    """
    sin_tol = math.sin(math.radians(angle_tol_deg))
    info = []
    for a, b in segs:
        L = math.dist(a, b)
        info.append((a, b, ((b[0] - a[0]) / L, (b[1] - a[1]) / L), L))
    cands = []
    for i, j in _near_parallel_pairs(info, wmax, angle_tol_deg):
        a1, b1, u1, L1 = info[i]
        a2, b2, u2, _ = info[j]
        if abs(u1[0] * u2[1] - u1[1] * u2[0]) > sin_tol:
            continue
        nx, ny = -u1[1], u1[0]
        d = (a2[0] - a1[0]) * nx + (a2[1] - a1[1]) * ny
        if not wmin - 1e-9 <= abs(d) <= wmax + 1e-9:
            continue
        t = sorted(((p[0] - a1[0]) * u1[0] + (p[1] - a1[1]) * u1[1]) for p in (a2, b2))
        lo, hi = max(0.0, t[0]), min(L1, t[1])
        if hi - lo < max(min_overlap, 1e-9):
            continue
        cands.append((abs(d), -(hi - lo), i, j, d, lo, hi))
    cands.sort()
    used: dict[int, list[tuple[float, float]]] = {}

    def free(k: int, lo: float, hi: float, ref: int) -> bool:
        # intervals are stored in the parameter space of segment `ref`=k itself
        return all(hi <= s + 1e-6 or lo >= e - 1e-6 for s, e in used.get(k, []))

    members = []
    for _, _, i, j, d, lo, hi in cands:
        a1, _, u1, _ = info[i]
        a2, _, u2, _ = info[j]
        # interval in j's own parameter space
        pts = [(a1[0] + u1[0] * t + (-u1[1]) * d, a1[1] + u1[1] * t + u1[0] * d) for t in (lo, hi)]
        tj = sorted(((p[0] - a2[0]) * u2[0] + (p[1] - a2[1]) * u2[1]) for p in pts)
        if not (free(i, lo, hi, i) and free(j, tj[0], tj[1], j)):
            continue
        used.setdefault(i, []).append((lo, hi))
        used.setdefault(j, []).append((tj[0], tj[1]))
        half = d / 2
        ca = (a1[0] + u1[0] * lo - u1[1] * half, a1[1] + u1[1] * lo + u1[0] * half)
        cb = (a1[0] + u1[0] * hi - u1[1] * half, a1[1] + u1[1] * hi + u1[0] * half)
        members.append(Member(kind=kind, a=ca, b=cb, width=abs(d), source=layer))
    unpaired = [(info[k][0], info[k][1]) for k in range(len(info)) if k not in used]
    return members, unpaired


def classify_column(poly: list[Point] | None, circle: tuple[Point, float] | None,
                    layer: str) -> Column:
    if circle is not None:
        c, r = circle
        return Column(center=c, shape="circle", dims={"d": 2 * r}, source=layer)
    assert poly is not None
    props = section_properties([poly])
    center = (props["centroid"]["x"], props["centroid"]["y"])
    if len(poly) == 4:
        e = [(poly[(k + 1) % 4][0] - poly[k][0], poly[(k + 1) % 4][1] - poly[k][1]) for k in range(4)]
        lens = [math.hypot(*v) for v in e]
        right = all(abs(e[k][0] * e[(k + 1) % 4][0] + e[k][1] * e[(k + 1) % 4][1])
                    <= 1e-6 * lens[k] * lens[(k + 1) % 4] for k in range(4))
        if right:
            ang = math.degrees(math.atan2(e[0][1], e[0][0])) % 180.0
            if ang >= 90.0 - 1e-9:           # keep angle in [0, 90): swap sides
                ang -= 90.0
                lens = lens[1:] + lens[:1]
            return Column(center=center, shape="rect", dims={"a": lens[0], "b": lens[1]},
                          angle_deg=round(ang, 6), source=layer)
    return Column(center=center, shape="polygon", dims={"area": props["area"]},
                  polygon=poly, source=layer)


# --- graph -------------------------------------------------------------------------
class _Nodes:
    def __init__(self, snap: float) -> None:
        self.snap = snap
        self.pts: list[Point] = []
        self._grid: dict[tuple[int, int], list[int]] = {}

    def find(self, p: Point) -> int | None:
        gx, gy = round(p[0] / self.snap), round(p[1] / self.snap)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for k in self._grid.get((gx + dx, gy + dy), []):
                    if math.dist(self.pts[k], p) <= self.snap:
                        return k
        return None

    def get(self, p: Point) -> int:
        k = self.find(p)
        if k is not None:
            return k
        gx, gy = round(p[0] / self.snap), round(p[1] / self.snap)
        self.pts.append(p)
        self._grid.setdefault((gx, gy), []).append(len(self.pts) - 1)
        return len(self.pts) - 1


def _project(p: Point, a: Point, b: Point) -> tuple[float, float]:
    """(t along a→b in [0,L], perpendicular distance)."""
    L = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    t = (p[0] - a[0]) * ux + (p[1] - a[1]) * uy
    return t, abs(-(p[0] - a[0]) * uy + (p[1] - a[1]) * ux)


def _intersect(a: Point, b: Point, c: Point, d: Point) -> tuple[float, float, Point] | None:
    r = (b[0] - a[0], b[1] - a[1])
    s = (d[0] - c[0], d[1] - c[1])
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) < 1e-12:
        return None
    t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / den
    u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / den
    return t, u, (a[0] + t * r[0], a[1] + t * r[1])


def join_segment_ends(members: list[Member], snap: float, max_angle: float = 30.0) -> int:
    """Pieces of one curved or kinked beam/wall (AutoSTRAP: curved beams become a
    series of straight beams) stop short of each other: where an end of one and
    an end of another of the same kind and width are closer than the width and
    the direction changes by less than max_angle, move both ends to the
    intersection of their centre lines."""
    count = 0
    ends = [(m, e) for m in members for e in ("a", "b")]
    for i, (m, e) in enumerate(ends):
        for o, f in ends[i + 1:]:
            if o is m or o.kind != m.kind or abs(o.width - m.width) > snap:
                continue
            p, q = getattr(m, e), getattr(o, f)
            gap = math.dist(p, q)
            if not snap < gap <= max(m.width, o.width):
                continue
            pm = m.b if e == "a" else m.a          # the other end of m
            po = o.b if f == "a" else o.a
            u = ((p[0] - pm[0]) / m.length, (p[1] - pm[1]) / m.length)     # m outward
            v = ((po[0] - q[0]) / o.length, (po[1] - q[1]) / o.length)     # o onward
            cos = max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))
            if math.degrees(math.acos(cos)) >= max_angle:
                continue
            hit = _intersect(pm, p, po, q)
            reach = max(m.width, o.width)
            if not hit or math.dist(hit[2], p) > reach or math.dist(hit[2], q) > reach:
                continue                  # never pull a member off its own line
            x = hit[2]
            setattr(m, e, x)
            setattr(o, f, x)
            count += 1
    return count


def extend_to_junctions(members: list[Member], columns: list[Column], snap: float) -> int:
    """Close the gap left when a member drawn by its faces stops at the face of
    another member or column: extend the centre line to the other centre line
    (or column centre) if the gap is within half their widths. Returns count."""
    moved = 0
    for m in members:
        for end in ("a", "b"):
            p = getattr(m, end)
            q = m.b if end == "a" else m.a
            dirx, diry = (p[0] - q[0]) / m.length, (p[1] - q[1]) / m.length
            best = None
            for col in columns:
                reach = max(col.dims.get("a", 0), col.dims.get("b", 0), col.dims.get("d", 0),
                            math.sqrt(col.dims.get("area", 0)))
                t, off = _project(col.center, q, p)
                gap = t - m.length
                if -snap <= gap <= reach / 2 + snap and off <= reach / 2 + snap and gap > snap:
                    cand = (gap, col.center)
                    best = min(best, cand) if best else cand
            for o in members:
                if o is m:
                    continue
                hit = _intersect(q, (q[0] + dirx, q[1] + diry), o.a, o.b)
                if not hit:
                    continue
                t, u, pt = hit
                gap = t - m.length
                on_other = -snap / o.length <= u <= 1 + snap / o.length
                if snap < gap <= (o.width + m.width) / 2 + snap and on_other:
                    cand = (gap, pt)
                    best = min(best, cand) if best else cand
            if best:
                setattr(m, end, best[1])
                moved += 1
    return moved


@dataclass
class Plan:
    members: list[Member]
    columns: list[Column]
    warnings: list[str]
    unpaired: dict[str, int]
    texts_used: int
    contours: list[tuple[Point, Point]] = field(default_factory=list)   # contour-layer lines


def analyse(dwg: Drawing, opts: Options) -> Plan:
    """Drawing → members and columns in metres (one level)."""
    warnings: list[str] = list(dwg.warnings)
    k = _scale_factor(dwg, opts.units, warnings, opts.drawing_scale)
    sc = lambda p: (p[0] * k, p[1] * k)
    members: list[Member] = []
    columns: list[Column] = []
    unpaired: dict[str, int] = {}
    contours: list[tuple[Point, Point]] = []
    loose_beam_lines: list[tuple[Point, Point]] = []
    loose_wall_lines: list[tuple[Point, Point]] = []
    for layer, role in opts.roles.items():
        if role == "contour":
            contours += _merge_collinear([(sc(a), sc(b)) for a, b in dwg.segments.get(layer, [])],
                                         opts.snap)
            if dwg.circles.get(layer):
                warnings.append(f"layer {layer!r}: circles on a contour layer are ignored "
                                "(spaces need straight boundaries)")
        elif role in ("beam", "wall"):
            segs = [(sc(a), sc(b)) for a, b in dwg.segments.get(layer, [])]
            segs = _merge_collinear(segs, opts.snap)
            wmin, wmax = opts.beam_width if role == "beam" else opts.wall_width
            found, rest = pair_lines(segs, wmin, wmax, role, layer)
            members += found
            if role == "beam":
                loose_beam_lines += rest
            else:
                loose_wall_lines += rest
            if rest:
                unpaired[layer] = len(rest)
            if segs and len(rest) > 0.5 * len(segs):
                warnings.append(
                    f"layer {layer!r}: {len(rest)} of {len(segs)} lines did not pair as "
                    f"{role}s; the layer probably mixes other drawing content (AutoSTRAP "
                    "expects each element type on its own layer) - review the result")
        elif role == "column":
            for poly in dwg.polygons.get(layer, []):
                columns.append(classify_column([sc(p) for p in poly], None, layer))
            for c, r in dwg.circles.get(layer, []):
                columns.append(classify_column(None, (sc(c), r * k), layer))
            open_lines = len(dwg.segments.get(layer, [])) - sum(
                len(p) for p in dwg.polygons.get(layer, []))
            if open_lines > 0:
                warnings.append(f"layer {layer!r}: {open_lines} line(s) not forming closed "
                                "shapes were ignored (columns must be closed shapes)")
    # beam depths from text ("20/70": second number), documented AutoSTRAP rule
    tk = UNIT_NAMES[opts.text_units]
    used = 0
    beam_layers = {l for l, r in opts.roles.items() if r == "beam"}
    for t in dwg.texts:
        if t.layer not in beam_layers:
            continue
        m_ = _HEIGHT_TEXT.search(t.text)
        if not m_:
            continue
        depth = float(m_.group(2).replace(",", ".")) * tk
        at = sc(t.at)
        th = t.height * k
        best = None
        for mem in members:
            if mem.kind != "beam":
                continue
            u = mem.unit()
            ang = abs(math.degrees(math.atan2(u[1], u[0])) - t.angle_deg) % 180.0
            if min(ang, 180.0 - ang) > 10.0:
                continue
            tt, off = _project(at, mem.a, mem.b)
            if -th <= tt <= mem.length + th and off <= mem.width / 2 + th:
                best = min(best, (off, id(mem), mem)) if best else (off, id(mem), mem)
        if best:
            best[2].depth = depth
            best[2].depth_from_text = t.text
            used += 1
    for mem in members:
        if mem.kind == "beam" and mem.depth is None:
            mem.depth = opts.beam_depth
    wall_layers = {l for l, r in opts.roles.items() if r == "wall"}
    if wall_layers:
        wall_texts = [(sc(t.at), t.text) for t in dwg.texts if t.layer in wall_layers]
        members = detect_wall_openings(members, loose_wall_lines, wall_texts,
                                       UNIT_NAMES[opts.text_units], opts.snap, warnings)
        short = [m for m in members if m.kind == "wall" and m.length < opts.slab_min_size]
        if short:
            members = [m for m in members if m not in short]
            warnings.append(f"{len(short)} wall segment(s) shorter than the minimum element "
                            f"size ({opts.slab_min_size} m) ignored (AutoSTRAP rule)")
    if opts.flanged_beams:
        n_fl = detect_flanges(members, loose_beam_lines, opts.flange_max, opts.snap)
        warnings.append(f"flanged beams: {n_fl} beam(s) got an L/T flange from a third/fourth "
                        "parallel line")
    joined = join_segment_ends(members, opts.snap)
    if joined:
        warnings.append(f"{joined} segment joint(s) closed (curved or kinked members drawn "
                        "as straight pieces)")
    moved = extend_to_junctions(members, columns, opts.snap)
    if moved:
        warnings.append(f"{moved} member end(s) extended to meet an adjacent centre line/column")
    return Plan(members, columns, warnings, unpaired, used, contours)


_OPENING_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*[^\d\s+.,]\s*(\d+(?:[.,]\d+)?)")
_OPENING_SILL = re.compile(r"^\s*\+\s*(\d+(?:[.,]\d+)?)\s*$")
_SINGLE_NUMBER = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*$")


def _jambs(w: Member, lines: list[tuple[Point, Point]], snap: float) -> list[float]:
    """Positions along wall w (from w.a) of lines across it: perpendicular,
    about one wall thickness long, centred on the wall."""
    u = w.unit()
    out = []
    for a, b in lines:
        L = math.dist(a, b)
        if L <= snap or not 0.5 * w.width - snap <= L <= 1.5 * w.width + snap:
            continue
        v = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        if abs(u[0] * v[0] + u[1] * v[1]) > math.sin(math.radians(5)):
            continue
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        t, off = _project(mid, w.a, w.b)
        if off <= w.width / 2 + snap and -w.width - snap <= t <= w.length + w.width + snap:
            out.append(t)
    return sorted(out)


def detect_wall_openings(members: list[Member], lines: list[tuple[Point, Point]],
                         texts: list[tuple[Point, str]], text_unit: float, snap: float,
                         warnings: list[str]) -> list[Member]:
    """AutoSTRAP 2019 manual, Walls: an opening is identified by the two lines
    across the wall; its width comes from their positions (text ignored), its
    height from the text on the wall layer ('80/240' -> 240, or a single number),
    the sill from '+nnn' (default 100), in text units.

    Two drawing styles: wall face lines broken at the opening (two collinear wall
    pieces, the gap closed by the two lines - merged back into one wall), or face
    lines running through (both lines inside one wall)."""
    walls = [m for m in members if m.kind == "wall"]
    others = [m for m in members if m.kind != "wall"]
    for w in walls:                     # one direction convention, so pieces line up
        u = w.unit()
        if u[0] < -1e-9 or (abs(u[0]) <= 1e-9 and u[1] < 0):
            w.a, w.b = w.b, w.a
    found: list[tuple[Member, float, float]] = []
    # 1) gap between two collinear pieces of the same wall, closed by lines across
    merged = True
    while merged:
        merged = False
        for i, w in enumerate(walls):
            u = w.unit()
            for j, o in enumerate(walls):
                if j == i or abs(o.width - w.width) > snap:
                    continue
                uo = o.unit()
                if abs(u[0] * uo[1] - u[1] * uo[0]) > math.sin(math.radians(1)):
                    continue
                ta = sorted(_project(p, w.a, w.b)[0] for p in (o.a, o.b))
                if any(_project(p, w.a, w.b)[1] > snap for p in (o.a, o.b)):
                    continue                    # not on the same centre line
                if ta[0] < w.length + snap:
                    continue                    # o must lie beyond w's end b
                gap = (w.length, ta[0])
                far = o.a if _project(o.a, w.a, w.b)[0] > _project(o.b, w.a, w.b)[0] else o.b
                new = Member("wall", w.a, far, w.width, source=w.source)
                jb = _jambs(new, lines, snap)         # along the whole wall, gap included
                if not (any(abs(t - gap[0]) <= w.width + snap for t in jb)
                        and any(abs(t - gap[1]) <= w.width + snap for t in jb)):
                    continue
                new.openings = w.openings + o.openings
                pa = (w.a[0] + u[0] * gap[0], w.a[1] + u[1] * gap[0])
                pb = (w.a[0] + u[0] * gap[1], w.a[1] + u[1] * gap[1])
                found.append((new, pa, pb))
                walls = [x for k, x in enumerate(walls) if k not in (i, j)] + [new]
                merged = True
                break
            if merged:
                break
    # 2) both lines inside one wall (not the lines of an opening found in step 1)
    for w in walls:
        u = w.unit()
        known = [sorted((_project(pa, w.a, w.b)[0], _project(pb, w.a, w.b)[0]))
                 for ww, pa, pb in found if ww is w]
        inner = [t for t in _jambs(w, lines, snap) if snap < t < w.length - snap
                 and not any(lo - w.width - snap <= t <= hi + w.width + snap for lo, hi in known)]
        for t0, t1 in zip(inner[0::2], inner[1::2]):
            if t1 - t0 > snap:
                found.append((w, (w.a[0] + u[0] * t0, w.a[1] + u[1] * t0),
                              (w.a[0] + u[0] * t1, w.a[1] + u[1] * t1)))
    # texts: each goes to the nearest opening (within 1.5 m of it)
    notes: dict[int, dict] = {}
    for at, text in texts:
        best = None
        for k, (w, pa, pb) in enumerate(found):
            t, off = _project(at, pa, pb)
            L = math.dist(pa, pb)
            d = off if 0 <= t <= L else min(math.dist(at, pa), math.dist(at, pb))
            if d <= 1.5 and (best is None or d < best[0]):
                best = (d, k)
        if best is None:
            continue
        n = notes.setdefault(best[1], {})
        m_sill, m_pair, m_one = (_OPENING_SILL.match(text), _OPENING_SIZE.search(text),
                                 _SINGLE_NUMBER.match(text))
        if m_sill:
            n["sill"] = float(m_sill.group(1).replace(",", ".")) * text_unit
        elif m_pair:
            n["height"] = float(m_pair.group(2).replace(",", ".")) * text_unit
            n["text"] = text
        elif m_one:
            n["height"] = float(m_one.group(1).replace(",", ".")) * text_unit
            n["text"] = text
    no_height = 0
    for k, (w, pa, pb) in enumerate(found):
        n = notes.get(k, {})
        if "height" not in n:
            no_height += 1
            continue
        w.openings.append({"a": pa, "b": pb, "sill": n.get("sill", 100 * text_unit),
                           "height": n["height"], "text": n.get("text")})
    if no_height:
        warnings.append(f"{no_height} wall opening(s) found by their lines but without a "
                        "height text (e.g. 80/240) on the wall layer: not modelled")
    return others + walls


def detect_flanges(members: list[Member], lines: list[tuple[Point, Point]],
                   flange_max: float, snap: float, angle_tol_deg: float = 1.0) -> int:
    """AutoSTRAP: a beam drawn with 3 parallel lines is an L beam, with 4 a T
    beam. The web is the closest pair (already paired); a further parallel line
    beside it, overlapping at least half the beam, is the flange edge."""
    sin_tol = math.sin(math.radians(angle_tol_deg))
    count = 0
    # 4 lines: the two outer (flange) lines may have paired with each other into a
    # wider "beam" around the web - turn it back into the web's flange edges.
    wide = []
    for w in members:
        if w.kind != "beam":
            continue
        uw = w.unit()
        nw = (-uw[1], uw[0])
        for m in members:
            if m is w or m.kind != "beam" or m.width >= w.width - snap:
                continue
            u = m.unit()
            if abs(u[0] * uw[1] - u[1] * uw[0]) > sin_tol:
                continue
            off = (m.a[0] - w.a[0]) * nw[0] + (m.a[1] - w.a[1]) * nw[1]
            if abs(off) + m.width / 2 > w.width / 2 - snap:
                continue                         # web not inside the outer lines
            t = sorted(((p[0] - w.a[0]) * uw[0] + (p[1] - w.a[1]) * uw[1]) for p in (m.a, m.b))
            if min(w.length, t[1]) - max(0.0, t[0]) < 0.5 * m.length:
                continue
            # left/right in m's own frame (its normal may point the other way)
            nm = (-u[1], u[0])
            sgn = 1 if nm[0] * nw[0] + nm[1] * nw[1] > 0 else -1
            left = w.width / 2 - sgn * off - m.width / 2
            right = w.width / 2 + sgn * off - m.width / 2
            if sgn < 0:
                left, right = right, left
            if left <= flange_max + snap and right <= flange_max + snap:
                m.flange = (round(left, 6), round(right, 6))
                wide.append(w)
    for w in wide:
        if w in members:
            members.remove(w)
    for m in members:
        if m.kind != "beam" or m.length <= snap or m.flange != (0.0, 0.0):
            continue
        u = m.unit()
        n = (-u[1], u[0])
        best = {1: None, -1: None}
        for a, b in lines:
            L = math.dist(a, b)
            if L <= snap:
                continue
            v = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
            if abs(u[0] * v[1] - u[1] * v[0]) > sin_tol:
                continue
            off = (a[0] - m.a[0]) * n[0] + (a[1] - m.a[1]) * n[1]
            out = abs(off) - m.width / 2
            if not snap < out <= flange_max + snap:
                continue
            t = sorted(((p[0] - m.a[0]) * u[0] + (p[1] - m.a[1]) * u[1]) for p in (a, b))
            if min(m.length, t[1]) - max(0.0, t[0]) < 0.5 * m.length:
                continue
            side = 1 if off > 0 else -1
            if best[side] is None or out < best[side]:
                best[side] = out
        if best[1] or best[-1]:
            m.flange = (round(best[1] or 0.0, 6), round(best[-1] or 0.0, 6))
    return sum(1 for m in members if m.kind == "beam" and m.flange != (0.0, 0.0))


def _reach(c: Column) -> float:
    """Distance from a column's centre to its farthest face point."""
    if c.polygon:
        return max(math.dist(c.center, p) for p in c.polygon)
    if c.shape == "rect":
        return math.hypot(c.dims["a"], c.dims["b"]) / 2
    return c.dims.get("d", 0.0) / 2


def column_targets(columns: list[Column], lines: list[tuple[Point, Point]], snap: float
                   ) -> list[Point]:
    """Where each column connects to the model.

    A column whose centre lies on a beam/wall line connects there. Otherwise,
    within the column's own outline: the junction of two lines (e.g. a corner
    column at the slab edge), else the nearest point on a line (AutoSTRAP:
    "columns along the slab edge - connected to the node at the slab edge with
    an offset"). A column touching no line keeps its centre.
    """
    out: list[Point] = []
    for c in columns:
        reach = _reach(c) + snap
        near = []
        for a, b in lines:
            L = math.dist(a, b)
            if L <= snap:
                continue
            t, off = _project(c.center, a, b)
            if off <= reach and -snap <= t <= L + snap:
                tt = min(max(t, 0.0), L)
                near.append((off, (a[0] + (b[0] - a[0]) * tt / L, a[1] + (b[1] - a[1]) * tt / L),
                             (a, b)))
        if not near:
            out.append(c.center)
            continue
        near.sort(key=lambda n: n[0])
        if near[0][0] <= snap:
            out.append(c.center)
            continue
        best = None
        for x in range(len(near)):
            for y in range(x + 1, len(near)):
                (a1, b1), (a2, b2) = near[x][2], near[y][2]
                hit = _intersect(a1, b1, a2, b2)
                if not hit:
                    continue
                t, u, p = hit
                e1, e2 = snap / math.dist(a1, b1), snap / math.dist(a2, b2)
                if -e1 <= t <= 1 + e1 and -e2 <= u <= 1 + e2 and math.dist(p, c.center) <= reach:
                    d = math.dist(p, c.center)
                    best = min(best, (d, p)) if best else (d, p)
        out.append(best[1] if best else near[0][1])
    return out


def _split_points(members: list[Member], points: list[Point], snap: float,
                  extra: list[Point] = ()) -> list[list[Point]]:
    """For each member, the ordered points where it must be split: other
    members' ends and crossings, column connection points, mesh nodes."""
    out = []
    for m in members:
        pts = {0.0: m.a, m.length: m.b}
        others = [(o.a, o.b) for o in members if o is not m]
        for a, b in others:
            for p in (a, b):
                t, off = _project(p, m.a, m.b)
                if snap < t < m.length - snap and off <= snap:
                    pts[t] = p
            hit = _intersect(m.a, m.b, a, b)
            if hit:
                t, u, p = hit
                tl = t * m.length
                if snap < tl < m.length - snap and -1e-9 <= u <= 1 + 1e-9:
                    pts[tl] = p
        lo_x, hi_x = sorted((m.a[0], m.b[0]))
        lo_y, hi_y = sorted((m.a[1], m.b[1]))
        for p in list(points) + list(extra):
            if not (lo_x - snap <= p[0] <= hi_x + snap and lo_y - snap <= p[1] <= hi_y + snap):
                continue
            t, off = _project(p, m.a, m.b)
            if snap < t < m.length - snap and off <= snap:
                pts[t] = p
        # The same junction can be found twice (endpoint-on-member and line
        # intersection) with slightly different parameters: merge within snap.
        kept: list[float] = []
        for t in sorted(pts):
            if not kept or t - kept[-1] > snap:
                kept.append(t)
            elif t == m.length:
                kept[-1] = t
        out.append([pts[t] for t in kept])
    return out


def _subdivide(points: list[Point], size: float) -> list[Point]:
    res = [points[0]]
    for p, q in zip(points, points[1:]):
        n = max(1, math.ceil(math.dist(p, q) / size - 1e-9))
        res += [(p[0] + (q[0] - p[0]) * k / n, p[1] + (q[1] - p[1]) * k / n) for k in range(1, n + 1)]
    return res


def _ranges(nums: list[int]) -> list[str]:
    nums = sorted(set(nums))
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f"{nums[i]} TO {nums[j]}" if j > i else str(nums[i]))
        i = j + 1
    return out


def _chunks(items: list[str], n: int = 8) -> list[list[str]]:
    return [items[i:i + n] for i in range(0, len(items), n)] or [[]]


def _make_mesh(plan: Plan, targets: list[Point], opts: Options, extra: list[Point] = ()
               ) -> tuple[Mesh | None, list[Point], list[Point], str | None]:
    """Snap the plan to the mesh lines (closing < 2 cm gaps) and mesh the spaces."""
    fr = Frame(opts.slab_mesh_angle)
    lines = [(m.a, m.b) for m in plan.members] + plan.contours
    square = [ln for ln in lines if orientation(ln[0], ln[1], fr) is not None]
    if not square:
        return None, targets, list(extra), (
            "slab spaces not generated: no beam/wall/contour line is parallel or "
            f"perpendicular to the mesh direction ({opts.slab_mesh_angle:g} deg). "
            "Set slab_mesh_angle, or create those slabs in STRAP.")
    grid = mandatory_grid(square, list(targets) + list(extra), fr)
    for m in plan.members:
        m.a, m.b = grid.snap(m.a), grid.snap(m.b)
    plan.contours = [(grid.snap(a), grid.snap(b)) for a, b in plan.contours]
    targets = [grid.snap(p) for p in targets]
    extra = [grid.snap(p) for p in extra]
    is_sq = lambda ln: orientation(ln[0], ln[1], fr) is not None
    mesh = mesh_spaces(grid, [(m.a, m.b) for m in plan.members if is_sq((m.a, m.b))],
                       [c for c in plan.contours if is_sq(c)],
                       opts.slab_element_size, opts.slab_min_size,
                       skew=[(m.a, m.b) for m in plan.members if not is_sq((m.a, m.b))]
                       + [c for c in plan.contours if not is_sq(c)])
    return mesh, targets, extra, None


# --- BeamD ----------------------------------------------------------------------
def beamd_lines(members: list[Member], columns: list[Column], targets: list[Point],
                snap: float) -> dict:
    """Continuous beams and supports as AutoSTRAP transfers them to BEAMD
    (AutoSTRAP 2019 manual, "BEAMD"): beam segments meeting at less than 30
    degrees form one continuous beam; end supports are pinned on a beam or
    column, fixed on a wall whose long dimension is parallel to the beam,
    pinned on a wall whose short dimension is parallel to it. BEAMD's own
    files are binary: this is the data to enter or check there."""
    beams = [m for m in members if m.kind == "beam" and m.length > snap]
    walls = [m for m in members if m.kind == "wall"]
    keys = _Nodes(snap)
    at: dict[int, list[tuple[int, str]]] = {}
    for k, m in enumerate(beams):
        for end in ("a", "b"):
            at.setdefault(keys.get(getattr(m, end)), []).append((k, end))

    def outward(k: int, end: str) -> Point:
        m = beams[k]
        p, q = (m.a, m.b) if end == "a" else (m.b, m.a)
        return ((p[0] - q[0]) / m.length, (p[1] - q[1]) / m.length)

    link: dict[tuple[int, str], tuple[int, str]] = {}
    for ends in at.values():
        pairs = []
        for x in range(len(ends)):
            for y in range(x + 1, len(ends)):
                if ends[x][0] == ends[y][0]:
                    continue
                u, v = outward(*ends[x]), outward(*ends[y])
                dev = math.degrees(math.acos(max(-1.0, min(1.0, -(u[0] * v[0] + u[1] * v[1])))))
                if dev < 30.0:
                    pairs.append((dev, ends[x], ends[y]))
        for _, e1, e2 in sorted(pairs):
            if e1 not in link and e2 not in link:
                link[e1], link[e2] = e2, e1

    chains: list[list[tuple[int, str]]] = []     # (beam, entry end)
    seen: set[int] = set()
    starts = [(k, e) for k in range(len(beams)) for e in ("a", "b") if (k, e) not in link]
    starts += [(k, "a") for k in range(len(beams))]          # closed loops
    for k, e in starts:
        if k in seen:
            continue
        chain = []
        while k not in seen:
            seen.add(k)
            chain.append((k, e))
            exit_end = "b" if e == "a" else "a"
            nxt = link.get((k, exit_end))
            if not nxt:
                break
            k, e = nxt
        chains.append(chain)

    col_names = {}
    order = sorted(range(len(columns)), key=lambda i: (-round(columns[i].center[1], 2),
                                                       round(columns[i].center[0], 2)))
    for n, i in enumerate(order, 1):
        col_names[i] = f"C{n}"

    def on_wall(p: Point, direction: Point):
        for w in walls:
            t, off = _project(p, w.a, w.b)
            if -w.width / 2 - snap <= t <= w.length + w.width / 2 + snap and off <= w.width / 2 + snap:
                u = w.unit()
                parallel = abs(u[0] * direction[0] + u[1] * direction[1]) > math.cos(math.radians(45))
                return w, parallel
        return None, False

    out = []
    for n, chain in enumerate(chains, 1):
        pts = []
        for k, e in chain:
            m = beams[k]
            a, b = (m.a, m.b) if e == "a" else (m.b, m.a)
            if not pts:
                pts.append(a)
            pts.append(b)
        s_at = [0.0]
        for p, q in zip(pts, pts[1:]):
            s_at.append(s_at[-1] + math.dist(p, q))
        total = s_at[-1]

        def locate(p: Point) -> float | None:
            for i, (a, b) in enumerate(zip(pts, pts[1:])):
                if math.dist(a, b) <= 1e-12:
                    continue
                t, off = _project(p, a, b)
                if -snap <= t <= math.dist(a, b) + snap and off <= snap:
                    return s_at[i] + min(max(t, 0.0), math.dist(a, b))
            return None

        sup: dict[float, dict] = {}

        def add(s: float, entry: dict) -> None:
            for s0 in sup:
                if abs(s0 - s) <= snap:
                    return
            sup[s] = entry

        for i, tp in enumerate(targets):
            s = locate(tp)
            if s is not None:
                add(s, {"by": "column", "name": col_names[i]})
        mine = {k for k, _ in chain}
        for w in walls:                        # walls crossing the beam: interior supports
            for a, b in zip(pts, pts[1:]):
                hit = _intersect(a, b, w.a, w.b)
                if hit and 0.0 <= hit[0] <= 1.0 and 0.0 <= hit[1] <= 1.0:
                    s = locate(hit[2])
                    if s is not None and snap < s < total - snap:
                        add(s, {"by": "wall"})
        for end_s, p, d in ((0.0, pts[0], (pts[0][0] - pts[1][0], pts[0][1] - pts[1][1])),
                            (total, pts[-1], (pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]))):
            if any(abs(s0 - end_s) <= snap for s0 in sup):
                continue
            L = math.hypot(*d) or 1.0
            d = (d[0] / L, d[1] / L)
            w, parallel = on_wall(p, d)
            if w is not None:
                add(end_s, {"by": "wall", "wall_parallel": parallel})
                continue
            carrier = None
            for k, m in enumerate(beams):
                if k in mine:
                    continue
                t, off = _project(p, m.a, m.b)
                if -snap <= t <= m.length + snap and off <= max(m.width / 2, snap):
                    carrier = k
                    break
            if carrier is not None:
                add(end_s, {"by": "beam"})
        ordered = sorted(sup.items())
        supports = []
        for s, entry in ordered:
            is_end = abs(s) <= snap or abs(s - total) <= snap
            cond = "continuous"
            if is_end:
                cond = "fixed" if entry["by"] == "wall" and entry.get("wall_parallel") else "pinned"
            item = {"at_m": round(s, 3), "by": entry["by"], "end_condition": cond}
            if "name" in entry:
                item["column"] = entry["name"]
            supports.append(item)
        if not supports or supports[0]["at_m"] > snap:
            supports.insert(0, {"at_m": 0.0, "by": None, "end_condition": "free (cantilever)"})
        if supports[-1]["at_m"] < total - snap:
            supports.append({"at_m": round(total, 3), "by": None,
                             "end_condition": "free (cantilever)"})
        spans = [round(b["at_m"] - a["at_m"], 3) for a, b in zip(supports, supports[1:])]
        sections = sorted({(round(beams[k].width, 3), round(beams[k].depth or 0, 3),
                            beams[k].flange) for k, _ in chain})
        out.append({"name": f"B{n}", "length_m": round(total, 3), "spans_m": spans,
                    "supports": supports,
                    "sections_m": [{"width": w, "depth": d,
                                    **({"flange_left": f[0], "flange_right": f[1]}
                                       if f != (0.0, 0.0) else {})}
                                   for w, d, f in sections],
                    "start": [round(v, 3) for v in pts[0]], "end": [round(v, 3) for v in pts[-1]],
                    "path": [[round(v, 6) for v in p] for p in pts]})
    return {
        "beams": out,
        "columns": [{"name": col_names[i], "center": [round(v, 3) for v in columns[i].center],
                     "connected_at": [round(v, 3) for v in targets[i]]}
                    for i in order],
        "notes": ["BEAMD files are binary: enter or check these lines in BEAMD (or transfer "
                  "from AutoSTRAP); continuous where the angle between spans is < 30 deg",
                  "end supports (manual): beam/column -> pinned; wall with its long dimension "
                  "parallel to the beam -> fixed; wall with its short dimension parallel -> pinned",
                  "for BEAMD transfer all slab loads must be beam loads (AutoSTRAP); column "
                  "reactions need a solved model"],
    }


def _beamd_with_numbers(bd: dict, beam_segs, per_level, numbers, supports, levels,
                        plane: bool, base: float, snap: float) -> dict:
    """Add STRAP numbers: each continuous beam's members per level (in order along
    the beam, with the station of each member's start) and each column's support
    node, so results can be matched to BEAMD beams and to columns."""
    for b in bd["beams"]:
        path = [tuple(p) for p in b["path"]]
        cum = [0.0]
        for p, q in zip(path, path[1:]):
            cum.append(cum[-1] + math.dist(p, q))

        def station(pt):
            for i, (p, q) in enumerate(zip(path, path[1:])):
                L = math.dist(p, q)
                if L <= 1e-12:
                    continue
                t, off = _project(pt, p, q)
                if -snap <= t <= L + snap and off <= snap:
                    return cum[i] + min(max(t, 0.0), L)
            return None

        per: dict[str, list] = {}
        for no, a, c, z in beam_segs:
            sa, sc_ = station(a), station(c)
            if sa is not None and sc_ is not None:
                per.setdefault(f"{z:g}", []).append((min(sa, sc_), no, sa > sc_))
        b["members"] = {z: [{"member": no, "from_m": round(s0, 3), "reversed": rev}
                            for s0, no, rev in sorted(items)] for z, items in per.items()}
    z_sup = 0.0 if plane else base
    nodes = per_level.get(z_sup)
    for c in bd["columns"]:
        k = nodes.find(tuple(c["connected_at"])) if nodes else None
        n = numbers.get((z_sup, k)) if k is not None else None
        c["support_node"] = n if n in supports else None
    return bd


@dataclass
class Model:
    geometry: str
    loads: str | None
    report: dict


@dataclass
class _Prep:
    """One drawing prepared for the model: members split at their nodes, columns'
    connection points, the slab mesh and the point-load points on it."""
    plan: Plan
    levels: list[float]
    warnings: list[str]
    targets: list[Point]
    mesh: Mesh | None
    load_pts: dict[int, Point]
    beam_runs: list[tuple[Member, list[Point]]]
    wall_runs: list[tuple[Member, list[Point]]]
    offsets: list[float]

    @property
    def areas(self) -> list:
        return [a for sp in (self.mesh.areas if self.mesh else []) for a in sp]

    def standing_points(self) -> list[Point]:
        """Plan points where this drawing's columns and walls meet the floor below."""
        return list(self.targets) + [p for _, pts in self.wall_runs for p in pts]


def _prepare(plan: Plan, opts: Options, plane: bool, levels: list[float],
             loads: dict[int, Point], below: list[Point] = ()) -> _Prep:
    """Mesh and split one drawing. ``below`` = points where the storey above
    (from another drawing) stands on this drawing's floor: beams are split and
    slab mesh lines pass there, so those columns and walls connect."""
    warnings = list(plan.warnings)
    slab_on = opts.slab_thickness is not None
    slab_to_beams = opts.slab_load_to.startswith("beams") and bool(opts.slab_dead or opts.slab_live)
    need_spaces = slab_on or slab_to_beams
    lines = [(m.a, m.b) for m in plan.members] + (plan.contours if need_spaces else [])
    targets = column_targets(plan.columns, lines, opts.snap)
    keys = list(loads)
    load_pts = [loads[i] for i in keys]
    below = list(below)
    mesh = None
    if need_spaces:
        mesh, targets, extra, why = _make_mesh(plan, targets, opts, load_pts + below)
        load_pts, below = extra[:len(load_pts)], extra[len(load_pts):]
        if why:
            warnings.append(why)
        elif mesh:
            warnings += mesh.warnings
            if not mesh.cells:
                warnings.append("no space (area enclosed by beams, walls or contour lines) "
                                "was found: no slab elements / slab loads")
    elif plan.contours:
        warnings.append("contour lines found but slab_thickness not given: no slab elements")
    if opts.flanged_beams and slab_on and any(m.flange != (0.0, 0.0) for m in plan.members):
        warnings.append("flanged beams AND slab elements: the flange and the slab overlap "
                        "(slab stiffness counted twice) - use one or the other")
    opening_pts = [pt for m in plan.members for o in m.openings for pt in (o["a"], o["b"])]
    split = _split_points(plan.members, targets, opts.snap,
                          (mesh.nodes if mesh and slab_on else []) + opening_pts + below)
    beam_runs: list[tuple[Member, list[Point]]] = []
    wall_runs: list[tuple[Member, list[Point]]] = []
    for m, pts in zip(plan.members, split):
        if m.kind == "beam":
            beam_runs.append((m, _subdivide(pts, opts.beam_piece_length)
                              if opts.beam_piece_length else pts))
        elif plane:
            wall_runs.append((m, pts))
        else:
            wall_runs.append((m, _subdivide(pts, opts.wall_element_size)))
    return _Prep(plan=plan, levels=levels, warnings=warnings, targets=targets, mesh=mesh,
                 load_pts=dict(zip(keys, load_pts)), beam_runs=beam_runs, wall_runs=wall_runs,
                 offsets=[math.dist(c.center, t) for c, t in zip(plan.columns, targets)])


def _prepare_all(plans: dict[float, Plan], levels: list[float], opts: Options, plane: bool,
                 load_xy: list[Point]) -> tuple[dict[float, _Prep], list[_Prep], list[str]]:
    """Prepare each distinct drawing once. With several drawings, a floor's
    drawing also gets the points where the storey above stands on it; that can
    add nodes to the storey above's walls in turn, so repeat until stable."""
    distinct: list[Plan] = []
    for z in levels:
        if all(plans[z] is not p for p in distinct):
            distinct.append(plans[z])
    own = {id(p): [z for z in levels if plans[z] is p] for p in distinct}

    def loads_for(p: Plan) -> dict[int, Point]:
        out = {}
        for i, (pl, xy) in enumerate(zip(opts.point_loads, load_xy)):
            z = float(pl.get("z", levels[-1]))
            if (z in own[id(p)]) or (len(distinct) == 1):
                out[i] = xy
        return out

    if len(distinct) == 1:
        p = distinct[0]
        prep = _prepare(p, opts, plane, own[id(p)], loads_for(p))
        return {z: prep for z in levels}, [prep], []

    preps = {id(p): _prepare(copy.deepcopy(p), opts, plane, own[id(p)], loads_for(p))
             for p in distinct}
    used_below: dict[int, tuple] = {id(p): () for p in distinct}
    warnings: list[str] = []
    for _ in range(6):
        changed = False
        for p in distinct:
            pts: list[Point] = []
            for z in own[id(p)]:
                i = levels.index(z)
                if i + 1 < len(levels) and plans[levels[i + 1]] is not p:
                    pts += preps[id(plans[levels[i + 1]])].standing_points()
            key = tuple(sorted({(round(x, 4), round(y, 4)) for x, y in pts}))
            if key != used_below[id(p)]:
                used_below[id(p)] = key
                preps[id(p)] = _prepare(copy.deepcopy(p), opts, plane, own[id(p)],
                                        loads_for(p), [tuple(k) for k in key])
                changed = True
        if not changed:
            break
    else:
        warnings.append("drawings per floor: the nodes where storeys stand on each other did "
                        "not settle; check the column/wall connections between floors")
    for prep in preps.values():
        tag = "levels " + ", ".join(f"{z:g}" for z in prep.levels)
        prep.warnings = [f"{tag}: {w}" for w in prep.warnings]
    order = [preps[id(p)] for p in distinct]
    return {z: preps[id(plans[z])] for z in levels}, order, warnings


def _detected(plan: Plan) -> dict:
    beams = [m for m in plan.members if m.kind == "beam"]
    walls = [m for m in plan.members if m.kind == "wall"]
    return {
        "beams": len(beams), "walls": len(walls), "columns": len(plan.columns),
        "contour_lines": len(plan.contours),
        "beam_depths_from_text": plan.texts_used,
        "beam_sections": sorted({(round(m.width, 3), round(m.depth, 3)) for m in beams}),
        "wall_thicknesses": sorted({round(m.width, 3) for m in walls}),
        "column_shapes": sorted({c.shape for c in plan.columns}),
    }


def build_model(plan: Plan | dict[float, Plan], opts: Options) -> Model:
    """Build the STRAP model. ``plan`` is one drawing for every level, or (space
    models) a mapping level -> drawing: each floor's beams and slabs come from
    its own drawing, and the columns and walls between a level and the level
    below come from the upper level's drawing (AutoSTRAP: "columns and walls
    run from each level to the level below")."""
    opts.validate()
    plane = opts.model == "plane"
    levels = [0.0] if plane else sorted(opts.levels)
    support = opts.support or ("pinned" if plane else "fixed")
    if isinstance(plan, dict):
        plans = {float(z): p for z, p in plan.items()}
        if plane and len({id(p) for p in plans.values()}) > 1:
            raise ValueError("one drawing per floor needs model='space'")
        if not plane and sorted(plans) != levels:
            raise ValueError(f"drawings given for levels {sorted(plans)}, but levels are {levels}")
        if plane:
            plans = {0.0: next(iter(plans.values()))}
    else:
        plans = {z: plan for z in levels}
    slab_on = opts.slab_thickness is not None
    load_xy = [(float(pl["x"]), float(pl["y"])) for pl in opts.point_loads]
    prep_at, preps, warnings = _prepare_all(plans, levels, opts, plane, load_xy)
    multi = len(preps) > 1
    warnings = [w for p in preps for w in p.warnings] + warnings

    def in_opening(wall: Member, p: Point, z_rel: float | None = None) -> bool:
        """p (and the height above the level) strictly inside one of the wall's openings."""
        for o in wall.openings:
            t, _ = _project(p, o["a"], o["b"])
            if opts.snap < t < math.dist(o["a"], o["b"]) - opts.snap:
                if z_rel is None or o["sill"] < z_rel < o["sill"] + o["height"]:
                    return True
        return False

    coords: dict[int, tuple[float, float, float]] = {}
    per_level: dict[float, _Nodes] = {}
    numbers: dict[tuple[float, int], int] = {}

    def node(p: Point, z: float) -> int:
        """STRAP node number (from 1) for plan point p at elevation z."""
        local = per_level.setdefault(z, _Nodes(opts.snap)).get(p)
        if (z, local) not in numbers:
            numbers[(z, local)] = len(numbers) + 1
            q = per_level[z].pts[local]
            coords[numbers[(z, local)]] = (q[0], q[1], z)
        return numbers[(z, local)]

    props: list[str] = []
    prop_ids: dict[tuple, int] = {}
    groups: dict[int, list[int]] = {}
    beam_lines: list[str] = []
    quad_lines: list[str] = []
    supports: set[int] = set()
    used: set[int] = set()
    beam_ids: list[int] = []
    column_ids: list[int] = []
    slab_ids: list[int] = []
    wall_ids: list[int] = []
    beam_segs: list[tuple[int, Point, Point, float]] = []
    offs_ids: dict[tuple[float, float], int] = {}
    offs_members: dict[int, list[int]] = {}
    mem_no = 0

    def prop(key: tuple, line: str) -> int:
        if key not in prop_ids:
            prop_ids[key] = len(prop_ids) + 1
            props.append(f"{prop_ids[key]}  {line}  MAT  1")
        return prop_ids[key]

    for z in levels:
        P = prep_at[z]
        for m, pts in P.beam_runs:
            fl, fr_ = m.flange
            tf = opts.flange_thickness or opts.slab_thickness
            if plane and (fl or fr_) and tf:
                # strcm.chm T/L: H2 = flange width, H3 = depth, T1 = web, T2 = flange
                # thickness (x3 vertical in GRID, as for RECT). Accepted live.
                shape = "T" if fl and fr_ else "L"
                h2 = m.width + fl + fr_
                p = prop(("beam" + shape, round(m.width, 4), round(m.depth, 4), round(h2, 4),
                          round(tf, 4)),
                         f"COMP  {shape}  H2  {h2:.4g}  H3  {m.depth:.4g}  T1  {m.width:.4g}"
                         f"  T2  {tf:.4g}")
            elif plane:    # STRAP's own GRID form: "COMP RECT H3 <depth> H2 <width>", no BETA
                p = prop(("beam", round(m.width, 4), round(m.depth, 4)),
                         f"COMPUTE  RECT  H2  {m.width:.4g}  H3  {m.depth:.4g}")
            else:
                p = prop(("beam", round(m.width, 4), round(m.depth, 4)),
                         f"COMPUTE  RECT  H2  {m.depth:.4g}  H3  {m.width:.4g}")
            for a, b in zip(pts, pts[1:]):
                mem_no += 1
                na, nb = node(a, z), node(b, z)
                used.update((na, nb))
                beam_lines.append(f"{mem_no}  {na}  {nb}" + ("" if plane else "  ANGLE  90"))
                groups.setdefault(p, []).append(mem_no)
                beam_ids.append(mem_no)
                beam_segs.append((mem_no, coords[na][:2], coords[nb][:2], z))
        if slab_on and P.mesh and P.mesh.cells:
            p = prop(("slab", round(opts.slab_thickness, 4)), f"TH  {opts.slab_thickness:.4g}")
            for quad in P.mesh.cells:
                mem_no += 1
                ns = [node(q, z) for q in quad]
                used.update(ns)
                quad_lines.append(f"{mem_no}  " + "  ".join(map(str, ns)))
                groups.setdefault(p, []).append(mem_no)
                slab_ids.append(mem_no)

    unconnected: list[Point] = []
    floating_cols: list[str] = []
    floating_wall_nodes = 0
    if plane:
        P = preps[0]
        nodes0 = per_level.get(0.0)

        def existing(p: Point) -> int | None:
            if nodes0 is None:
                return None
            k = nodes0.find(p)
            return numbers.get((0.0, k)) if k is not None else None

        for c, t in zip(P.plan.columns, P.targets):
            n = existing(t)
            if n is not None and n in used:
                supports.add(n)
            else:
                unconnected.append(c.center)
        for wall, _pts in P.wall_runs:          # supports at the model's nodes on the wall line
            for n in used:
                x, y, _ = coords[n]
                t, off = _project((x, y), wall.a, wall.b)
                if (-opts.snap <= t <= wall.length + opts.snap and off <= opts.snap
                        and not in_opening(wall, (x, y))):
                    supports.add(n)
        if P.wall_runs and not supports:
            warnings.append("plane model: walls become supports only where beams or slab "
                            "elements meet them; none do")
    else:
        below = [opts.base] + levels[:-1]
        storey_nodes: dict[float, set[int]] = {}     # nodes of the columns/walls under level z
        for z_top, z_bot in zip(levels, below):
            P = prep_at[z_top]
            mine = storey_nodes.setdefault(z_top, set())
            under = used | storey_nodes.get(z_bot, set())

            def stands(n: int) -> bool:
                return z_bot == opts.base or n in under
            for c, t in zip(P.plan.columns, P.targets):
                if c.shape == "rect":
                    key = ("col", round(c.dims["a"], 4), round(c.dims["b"], 4))
                    p = prop(key, f"COMPUTE  RECT  H2  {c.dims['b']:.4g}  H3  {c.dims['a']:.4g}")
                elif c.shape == "circle":
                    p = prop(("colc", round(c.dims["d"], 4)), f"COMP  CIRC  H2  {c.dims['d']:.4g}")
                else:
                    sp = section_properties([c.polygon])
                    p = prop(("colp", round(sp["area"], 6), round(sp["Ix"], 8)),
                             f"A  {sp['area']:.6g}  I2  {sp['Iy']:.6g}  I3  {sp['Ix']:.6g}")
                mem_no += 1
                beta = c.angle_deg if c.shape == "rect" else 0.0
                nt = node(t, z_top)
                if nt not in used:
                    unconnected.append(c.center)
                nb = node(t, z_bot)
                if multi and not stands(nb):
                    floating_cols.append(f"({c.center[0]:.2f}, {c.center[1]:.2f}) at {z_bot:g}")
                mine.update((nb, nt))
                beam_lines.append(f"{mem_no}  {nb}  {nt}  ANGLE  {beta:.6g}")
                groups.setdefault(p, []).append(mem_no)
                column_ids.append(mem_no)
                dx, dy = c.center[0] - t[0], c.center[1] - t[1]
                if opts.column_offsets and math.hypot(dx, dy) > opts.snap:
                    key = (round(dx, 4), round(dy, 4))
                    k = offs_ids.setdefault(key, len(offs_ids) + 1)
                    offs_members.setdefault(k, []).append(mem_no)
            h = z_top - z_bot
            nv = max(1, math.ceil(h / opts.wall_element_size - 1e-9))
            for m, pts in P.wall_runs:
                p = prop(("wall", round(m.width, 4)), f"TH  {m.width:.4g}")
                rel = {round(h * r / nv, 6) for r in range(nv + 1)}
                for o in m.openings:            # element lines at sill and head
                    for zr in (o["sill"], o["sill"] + o["height"]):
                        if opts.snap < zr < h - opts.snap:
                            rel.add(round(zr, 6))
                rel = sorted(rel)
                bottom: set[int] = set()
                for a, b in zip(pts, pts[1:]):
                    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                    for r0, r1 in zip(rel, rel[1:]):
                        if in_opening(m, mid, (r0 + r1) / 2):
                            continue            # the opening: no wall element
                        za, zb = z_bot + r0, z_bot + r1
                        n1, n2 = node(a, za), node(b, za)
                        n3, n4 = node(a, zb), node(b, zb)
                        mem_no += 1
                        # STRAP QUAD order (as in STRAP's own GEOIN): n1 n2 bottom, n3 n4 top
                        quad_lines.append(f"{mem_no}  {n1}  {n2}  {n3}  {n4}")
                        groups.setdefault(p, []).append(mem_no)
                        wall_ids.append(mem_no)
                        mine.update((n1, n2, n3, n4))
                        if r0 == rel[0]:
                            bottom.update((n1, n2))
                if multi:
                    floating_wall_nodes += sum(1 for n in bottom if not stands(n))
        supports.update(n for n, (_, _, z) in coords.items() if abs(z - opts.base) < 1e-9)
    if unconnected:
        warnings.append(
            f"{len(unconnected)} column(s) touch no beam, wall or slab"
            + (" and got no support" if plane else " at their top")
            + ": " + ", ".join(f"({x:.2f}, {y:.2f})" for x, y in unconnected[:10]))
    if floating_cols:
        warnings.append(f"{len(floating_cols)} column(s) of an upper drawing stand on no beam, "
                        "slab, column or wall of the floor below: " + ", ".join(floating_cols[:10]))
    if floating_wall_nodes:
        warnings.append(f"{floating_wall_nodes} wall bottom node(s) of an upper drawing stand on "
                        "no beam, slab, column or wall of the floor below")

    geom = GeometryFile("REPLACE")
    if opts.force_unit.upper() == "TON":
        geom._units = "/ Units M Ton"          # exactly as STRAP writes it in its own GEOIN
    else:
        geom.set_units("KN", "M")
    geom.section("/ MATERIAL", [opts.material])
    geom.add_joints([Joint(no=k, x=round(x, 6), y=round(y, 6), z=round(z, 6))
                     for k, (x, y, z) in sorted(coords.items())],
                    coord2d=plane, model_type="GRID" if plane else None)
    # OFFS as STRAP writes it ("OFFS 1 GLO BX2 0.2" / "OFFS 1 7 12"; strcm.chm Offsets):
    # global offsets at both column ends put the column on its true axis.
    offs_lines = []
    for (dx, dy), k in sorted(offs_ids.items(), key=lambda kv: kv[1]):
        parts = [f"{ax}  {v:g}" for ax, v in (("AX1", dx), ("AX2", dy), ("BX1", dx), ("BX2", dy))
                 if abs(v) > 1e-9]
        offs_lines.append(f"OFFS  {k}  GLO  " + "  ".join(parts))
    geom.section("/ PROPERTY DEFINITION", props + offs_lines)
    geom.section("/ PROPERTY NUMBER",
                 [f"{p}  " + "  ".join(chunk) for p, ids in sorted(groups.items())
                  for chunk in _chunks(_ranges(ids))]
                 + [f"OFFS  {k}  " + "  ".join(chunk) for k, ids in sorted(offs_members.items())
                    for chunk in _chunks(_ranges(ids))])
    incid = list(beam_lines)
    if quad_lines:                       # header layout as STRAP writes it / accepted live
        incid = (["BEAM"] if incid else []) + incid + ["QUAD"] + quad_lines
    geom.section("/ MEMBER INCIDENCES", incid)
    dofs = "X1  X2  X3  X4  X5  X6" if support == "fixed" else "X1  X2  X3"
    geom.section("/ RESTRAINTS", [f"{dofs}  " + "  ".join(chunk)
                                  for chunk in _chunks(_ranges(sorted(supports)))]
                 if supports else [])

    # point loads: on a beam -> "P GLOB FX3 -f XP d B m"; at a node -> joint load
    point_beam: dict[str, list[BeamLoad]] = {"dead": [], "live": []}
    point_joint: dict[str, list[JointLoad]] = {"dead": [], "live": []}
    not_applied = []
    for i, pl in enumerate(opts.point_loads):
        z = float(pl.get("z", levels[-1]))
        pt = prep_at[z].load_pts.get(i, load_xy[i]) if z in prep_at else load_xy[i]
        hit = None
        for no, a, b, zz in beam_segs:
            if abs(zz - z) > 1e-9:
                continue
            L = math.dist(a, b)
            t, off = _project(pt, a, b)
            if off <= opts.snap and -opts.snap <= t <= L + opts.snap:
                hit = (no, t, L)
                break
        k = per_level.get(z).find(pt) if per_level.get(z) else None
        n = numbers.get((z, k)) if k is not None else None
        for key in ("dead", "live"):
            f = pl.get(key)
            if not f:
                continue
            if hit and opts.snap < hit[1] < hit[2] - opts.snap:
                point_beam[key].append(BeamLoad(kind="P", direction="FX3", global_axis=True,
                                                values=[-abs(f)], positions=[round(hit[1], 4)],
                                                members=[hit[0]]))
            elif n is not None and n in used:
                point_joint[key].append(JointLoad(direction="FX3", magnitude=-abs(f), nodes=[n]))
            else:
                not_applied.append((pl["x"], pl["y"]))
    if not_applied:
        warnings.append(f"{len(not_applied)} point load(s) not on a beam or model node, not "
                        "applied: " + ", ".join(f"({x}, {y})" for x, y in not_applied[:10]))

    loads_text = None
    lf = LoadsFile()
    any_areas = any(p.areas for p in preps)
    # one-way slabs (AutoSTRAP "Beam loads - unidirectional", 50% to each end):
    # a rectangular space spanning along x sends q*Lx/2 per metre to its two
    # edges across x, if those edges are beams. Other spaces: two-way (STRAP).
    oneway_lines: list[tuple[float, list[int]]] = []     # (width factor, beam members)
    oneway_fallback: dict[int, list] = {id(p): [] for p in preps}
    oneway_lost: list[str] = []
    if opts.slab_load_to in ("beams_x", "beams_y"):
        for P in preps:
            if not P.mesh:
                continue
            for sp in P.mesh.areas:
                if len(sp) != 1:
                    oneway_fallback[id(P)] += sp
                    continue
                c0, c1, c2 = sp[0]
                bx = (c1[0] - c0[0], c1[1] - c0[1])          # mesh-frame x side
                by = (c2[0] - c0[0], c2[1] - c0[1])          # mesh-frame y side
                span, along = (bx, by) if opts.slab_load_to == "beams_x" else (by, bx)
                L = math.hypot(*span)
                start = c0
                for edge_start in (start, (start[0] + span[0], start[1] + span[1])):
                    edge_end = (edge_start[0] + along[0], edge_start[1] + along[1])
                    for z in P.levels:
                        ids = [no for no, a, b, zz in beam_segs if abs(zz - z) < 1e-9
                               and _project(a, edge_start, edge_end)[1] <= opts.snap
                               and _project(b, edge_start, edge_end)[1] <= opts.snap
                               and -opts.snap <= _project(a, edge_start, edge_end)[0]
                               <= math.dist(edge_start, edge_end) + opts.snap
                               and -opts.snap <= _project(b, edge_start, edge_end)[0]
                               <= math.dist(edge_start, edge_end) + opts.snap]
                        if ids:
                            oneway_lines.append((L / 2, ids))
                        else:
                            oneway_lost.append(f"({edge_start[0]:.2f},{edge_start[1]:.2f})-"
                                               f"({edge_end[0]:.2f},{edge_end[1]:.2f})")
        n_fallback = sum(map(len, oneway_fallback.values()))
        if n_fallback:
            warnings.append(f"{n_fallback} slab area(s) in non-rectangular spaces "
                            "loaded two-way (STRAP distributes) instead of one-way")
        if oneway_lost:
            warnings.append(f"{len(oneway_lost)} one-way slab edge(s) have no beam (wall or "
                            "contour): that half of the strip load goes to the wall/support or "
                            "is not applied: " + ", ".join(oneway_lost[:6]))
    for title, key, wb, ws in (("DEAD", "dead", opts.dead_load, opts.slab_dead),
                               ("LIVE", "live", opts.live_load, opts.slab_live)):
        on_beams = bool(wb and beam_ids)
        on_slab = bool(ws and slab_ids) and opts.slab_load_to == "elements"
        to_beams = bool(ws and any_areas) and opts.slab_load_to.startswith("beams")
        selfw = opts.self_weight and key == "dead"
        if not (on_beams or on_slab or to_beams or point_beam[key] or point_joint[key] or selfw):
            continue
        case = lf.add_case(title)
        beam_case = list(point_beam[key])
        if selfw and (beam_ids or column_ids):   # strcm.chm: "S X3 -1 B list" (k = -1: down)
            beam_case += [BeamLoad(kind="SELF", direction="X3", magnitude=-1.0, members=chunk)
                          for chunk in _chunks(_ranges(beam_ids + column_ids))]
        if on_beams:      # "DIST GLOB FX3 w B ..." is the form accepted live
            beam_case += [BeamLoad(kind="DIST", direction="FX3", magnitude=-abs(wb),
                                   global_axis=True, members=chunk)
                          for chunk in _chunks(_ranges(beam_ids))]
        if beam_case:
            lf.beam_loads(case, beam_case)
        if point_joint[key]:
            lf.joint_loads(case, point_joint[key])
        if to_beams:
            # STRAP distributes the slab load to the surrounding beams; every floor of a
            # space model gets the spaces of its own drawing
            for z in ([None] if plane else levels):
                P = prep_at[levels[0] if z is None else z]
                two_way = P.areas if opts.slab_load_to == "beams" else oneway_fallback[id(P)]
                if two_way:
                    lf.global_loads(case, [GlobalLoad(magnitude=-abs(ws), apply="BEAM",
                                                      corners=[[round(v, 6) for v in c] for c in a])
                                           for a in two_way], level=z)
            if oneway_lines:
                lf.beam_loads(case, [BeamLoad(kind="DIST", direction="FX3", global_axis=True,
                                              magnitude=-abs(ws) * w, members=chunk)
                                     for w, ids in oneway_lines
                                     for chunk in _chunks(_ranges(ids))])
        if on_slab:       # STRAP's own "FX3P GL w EL ..."
            lf.pressures(case, [Pressure(direction="FX3P", global_axis=True,
                                         magnitude=-abs(ws), elements=chunk)
                                for chunk in _chunks(_ranges(slab_ids))])
        if selfw and (slab_ids or wall_ids):     # element self-weight: "S X3 -1 E list"
            lf.add(case, "/ PRESSURE", ["SELF  X3  -1  E  " + "  ".join(chunk)
                                        for chunk in _chunks(_ranges(slab_ids + wall_ids))])
    if lf._cases:
        loads_text = lf.render()

    all_members = [m for P in preps for m in P.plan.members]
    not_generated = []
    if not (opts.column_offsets and not plane):
        not_generated.append("rigid offsets (OFFS) for off-centre columns: they are connected "
                             "at the beam/slab node (see columns_connected_off_centre); "
                             "space models: column_offsets=true")
    if not plane and opts.flanged_beams:
        not_generated.append("L/T sections in space models (rectangular used; verified in "
                             "plane/GRID models only)")
    flanged = [m for m in all_members if m.kind == "beam" and m.flange != (0.0, 0.0)]
    if flanged and plane and not (opts.flange_thickness or opts.slab_thickness):
        warnings.append("flanges found but no flange_thickness/slab_thickness: rectangular used")
    if not slab_on:
        not_generated.insert(0, "slab elements (give slab_thickness to mesh the spaces)")
    offsets = [d for P in preps for d in P.offsets]
    if multi:
        detected = [{"levels": P.levels, **_detected(P.plan)} for P in preps]
        unpaired: dict[str, int] = {}
        for P in preps:
            for k, v in P.plan.unpaired.items():
                unpaired[k] = unpaired.get(k, 0) + v
    else:
        detected, unpaired = _detected(preps[0].plan), preps[0].plan.unpaired
    report = {
        "model": opts.model,
        "model_type": "GRID" if plane else "SPACE",
        "levels": levels,
        "nodes": len(coords),
        "beam_members": len(beam_ids),
        "column_members": len(column_ids),
        "wall_elements": len(quad_lines) - len(slab_ids),
        "slab_elements": len(slab_ids),
        "slab_load_to": opts.slab_load_to,
        "slab_area_loads": (sum(len(P.areas) for P in preps) if opts.slab_load_to == "beams"
                            else sum(map(len, oneway_fallback.values()))),
        "slab_oneway_beam_loads": len(oneway_lines),
        "point_loads": {"on_beams": sum(map(len, point_beam.values())),
                        "at_nodes": sum(map(len, point_joint.values())),
                        "not_applied": len(not_applied)},
        "flanged_beams": [{"width": round(m.width, 3), "depth": round(m.depth, 3),
                           "flange_left": m.flange[0], "flange_right": m.flange[1],
                           "shape": "T" if all(m.flange) else "L"} for m in flanged],
        "supports": len(supports),
        "support_type": support,
        "properties": len(props),
        "detected": detected,
        "wall_openings": [{"from": [round(v, 3) for v in o["a"]], "to": [round(v, 3) for v in o["b"]],
                           "width": round(math.dist(o["a"], o["b"]), 3), "sill": round(o["sill"], 3),
                           "height": round(o["height"], 3), "text": o["text"]}
                          for m in all_members for o in m.openings],
        "columns_connected_off_centre": sum(1 for d in offsets if d > opts.snap),
        "max_column_offset_m": round(max(offsets, default=0.0), 3),
        "unpaired_lines": unpaired,
        "warnings": warnings,
        "not_generated": not_generated,
        "beamd": _beamd_all(preps, beam_segs, per_level, numbers, supports, levels, plane, opts),
        "conventions": (
            f"units {opts.force_unit.upper()}/M. plane = MODEL GRID (COORD 2): beams 'COMPUTE RECT H2 <width> H3 "
            "<depth>' as STRAP writes GRID beams; supports X1 X2 X3 (pinned) or X1..X6 (fixed); "
            "slab QUADs 'TH <t>', nodes (x0,y0) (x1,y0) (x0,y1) (x1,y1). space: beams ANGLE 90 "
            "(H2 = depth), columns from lower to upper node, ANGLE = plan angle of side H3"),
    }
    if multi:
        report["drawings"] = len(preps)
    slab = [{"thickness_m": opts.slab_thickness, "spaces": P.mesh.spaces,
             "openings": P.mesh.openings, "element_size_m": opts.slab_element_size,
             "mesh_angle_deg": opts.slab_mesh_angle, "spaces_too_small": P.mesh.skipped_small,
             **({"levels": P.levels} if multi else {})} for P in preps if P.mesh]
    if slab:
        report["slab"] = slab if multi else slab[0]
    if not any(P.plan.members or P.plan.columns for P in preps):
        report["warnings"].append("no structural elements found with the given layer roles")
    return Model(geometry=geom.render(), loads=loads_text, report=report)


def _beamd_all(preps: list[_Prep], beam_segs, per_level, numbers, supports, levels,
               plane: bool, opts: Options) -> dict:
    """BEAMD lines per drawing; with several drawings the names get the drawing's
    levels (e.g. 'L3-B1') and only the lowest drawing's columns get support nodes."""
    out = None
    for P in preps:
        bd = _beamd_with_numbers(beamd_lines(P.plan.members, P.plan.columns, P.targets, opts.snap),
                                 [s for s in beam_segs if s[3] in P.levels], per_level, numbers,
                                 supports, levels, plane, opts.base, opts.snap)
        if len(preps) == 1:
            return bd
        tag = "L" + "+".join(f"{z:g}" for z in P.levels)
        for item in bd["beams"] + bd["columns"]:
            item["name"] = f"{tag}-{item['name']}"
            item["levels"] = P.levels
        if levels[0] not in P.levels:
            for c in bd["columns"]:
                c["support_node"] = None
        if out is None:
            out = bd
        else:
            out["beams"] += bd["beams"]
            out["columns"] += bd["columns"]
    return out


def convert(dwg: Drawing, opts: Options) -> Model:
    opts.validate()
    return build_model(analyse(dwg, opts), opts)

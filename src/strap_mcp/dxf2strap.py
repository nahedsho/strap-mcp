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
* **plane model** (one level): supports at every column and along every wall
  centre line ("STRAP model - notes");
* **space model** (levels): columns and walls run from each level to the level
  below, down to the base where fixed supports are created.

Output follows the batch grammar ("Batch mode - geometry"): ``/ UNITS KN M``,
coordinates in metres, every member's local axes set explicitly (beams BETA 90
→ local x2 vertical, so H2 = depth; columns BETA = plan angle) instead of
relying on STRAP's default axes. Walls in space models are QUAD shell
elements with ``THICKNESS`` properties.

Not done (reported in the result): slab meshing of contour "spaces", wall
openings, L/T flanges, offsets/rigid links for eccentric members.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .cros import section_properties
from .dxfgeom import UNIT_NAMES, Drawing
from .geometry import GeometryFile, Joint
from .loads import BeamLoad, LoadsFile

ROLES = ("beam", "wall", "column", "contour", "ignore")

_ROLE_HINTS: tuple[tuple[str, re.Pattern], ...] = (
    ("column", re.compile(r"COL|PILLAR|PIER|STUTZ|STÜTZ|POTEAU", re.I)),
    ("wall", re.compile(r"WALL|MUR\b|WAND|SHEAR", re.I)),
    ("beam", re.compile(r"BEAM|GIRDER|JOIST|BALK|POUTRE|\bBM\b", re.I)),
    ("contour", re.compile(r"SLAB|CONTOUR|OUTLINE|EDGE|FLOOR|DECK", re.I)),
)
_NOT_STRUCTURAL = re.compile(r"DOOR|GLAZ|WIND|FURN|DIM|ANNO|TEXT|HATCH|GRID|AXIS|TITLE", re.I)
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
    support: str = "fixed"                   # fixed | pinned
    wall_node_spacing: float = 1.0           # plane: supports along walls (m)
    wall_element_size: float = 1.0           # space: wall QUAD size (m)
    snap: float = 0.01                       # node merge tolerance (m)
    material: str = "CONC"
    dead_load: float | None = None           # kN/m on all beams (case 1)
    live_load: float | None = None           # kN/m on all beams (case 2)

    def validate(self) -> None:
        bad = {k: v for k, v in self.roles.items() if v not in ROLES}
        if bad:
            raise ValueError(f"unknown roles {bad}; use {ROLES}")
        if self.model not in ("plane", "space"):
            raise ValueError("model must be 'plane' or 'space'")
        if self.model == "space" and (not self.levels or any(z <= self.base for z in self.levels)):
            raise ValueError("space model needs levels above the base")
        if self.units and self.units not in UNIT_NAMES:
            raise ValueError(f"units must be one of {sorted(UNIT_NAMES)}")
        if not self.drawing_scale > 0:
            raise ValueError("drawing_scale must be positive")
        if self.support not in ("fixed", "pinned"):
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

    def get(self, p: Point) -> int:
        gx, gy = round(p[0] / self.snap), round(p[1] / self.snap)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for k in self._grid.get((gx + dx, gy + dy), []):
                    if math.dist(self.pts[k], p) <= self.snap:
                        return k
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


def analyse(dwg: Drawing, opts: Options) -> Plan:
    """Drawing → members and columns in metres (one level)."""
    warnings: list[str] = list(dwg.warnings)
    k = _scale_factor(dwg, opts.units, warnings, opts.drawing_scale)
    sc = lambda p: (p[0] * k, p[1] * k)
    members: list[Member] = []
    columns: list[Column] = []
    unpaired: dict[str, int] = {}
    for layer, role in opts.roles.items():
        if role in ("beam", "wall"):
            segs = [(sc(a), sc(b)) for a, b in dwg.segments.get(layer, [])]
            segs = _merge_collinear(segs, opts.snap)
            wmin, wmax = opts.beam_width if role == "beam" else opts.wall_width
            found, rest = pair_lines(segs, wmin, wmax, role, layer)
            members += found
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
    moved = extend_to_junctions(members, columns, opts.snap)
    if moved:
        warnings.append(f"{moved} member end(s) extended to meet an adjacent centre line/column")
    return Plan(members, columns, warnings, unpaired, used)


def _split_points(members: list[Member], columns: list[Column], snap: float
                  ) -> list[list[Point]]:
    """For each member, the ordered points where it must be split."""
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
        for c in columns:
            t, off = _project(c.center, m.a, m.b)
            if snap < t < m.length - snap and off <= snap:
                pts[t] = c.center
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


@dataclass
class Model:
    geometry: str
    loads: str | None
    report: dict


def build_model(plan: Plan, opts: Options) -> Model:
    opts.validate()
    levels = [0.0] if opts.model == "plane" else sorted(opts.levels)
    split = _split_points(plan.members, plan.columns, opts.snap)

    # plan-level vertices (x, y) shared by every level
    beam_runs: list[tuple[Member, list[Point]]] = []
    wall_runs: list[tuple[Member, list[Point]]] = []
    for m, pts in zip(plan.members, split):
        if m.kind == "beam":
            beam_runs.append((m, pts))
        else:
            size = opts.wall_node_spacing if opts.model == "plane" else opts.wall_element_size
            wall_runs.append((m, _subdivide(pts, size)))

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
    beam_ids: list[int] = []
    column_ids: list[int] = []
    mem_no = 0

    def prop(key: tuple, line: str) -> int:
        if key not in prop_ids:
            prop_ids[key] = len(prop_ids) + 1
            props.append(f"{prop_ids[key]}  {line}  MAT  1")
        return prop_ids[key]

    for z in levels:
        for m, pts in beam_runs:
            p = prop(("beam", round(m.width, 4), round(m.depth, 4)),
                     f"COMPUTE  RECT  H2  {m.depth:.4g}  H3  {m.width:.4g}")
            for a, b in zip(pts, pts[1:]):
                mem_no += 1
                beam_lines.append(f"{mem_no}  {node(a, z)}  {node(b, z)}  ANGLE  90")
                groups.setdefault(p, []).append(mem_no)
                beam_ids.append(mem_no)
        if opts.model == "plane":
            for _wall, pts in wall_runs:
                supports.update(node(p, z) for p in pts)
            supports.update(node(c.center, z) for c in plan.columns)

    if opts.model == "space":
        below = [opts.base] + levels[:-1]
        for z_top, z_bot in zip(levels, below):
            for c in plan.columns:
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
                beam_lines.append(f"{mem_no}  {node(c.center, z_bot)}  {node(c.center, z_top)}"
                                  f"  ANGLE  {beta:.6g}")
                groups.setdefault(p, []).append(mem_no)
                column_ids.append(mem_no)
            h = z_top - z_bot
            nv = max(1, math.ceil(h / opts.wall_element_size - 1e-9))
            for m, pts in wall_runs:
                p = prop(("wall", round(m.width, 4)), f"THICKNESS  {m.width:.4g}")
                for a, b in zip(pts, pts[1:]):
                    for r in range(nv):
                        za, zb = z_bot + h * r / nv, z_bot + h * (r + 1) / nv
                        n1, n2 = node(a, za), node(b, za)
                        n3, n4 = node(a, zb), node(b, zb)
                        mem_no += 1
                        # ring order n1, n2, n4, n3: n1/n4 and n2/n3 are diagonals
                        quad_lines.append(f"{mem_no}  {n1}  {n2}  {n3}  {n4}")
                        groups.setdefault(p, []).append(mem_no)
        supports.update(n for n, (_, _, z) in coords.items() if abs(z - opts.base) < 1e-9)

    geom = GeometryFile("REPLACE").set_units("KN", "M")
    geom.section("/ MATERIAL", [opts.material])
    geom.add_joints([Joint(no=k, x=round(x, 6), y=round(y, 6), z=round(z, 6))
                     for k, (x, y, z) in sorted(coords.items())])
    geom.section("/ PROPERTY DEFINITION", props)
    geom.section("/ PROPERTY NUMBER",
                 [f"{p}  " + "  ".join(chunk) for p, ids in sorted(groups.items())
                  for chunk in _chunks(_ranges(ids))])
    incid = list(beam_lines)
    if quad_lines:
        incid += ["QUAD"] + quad_lines
    geom.section("/ MEMBER INCIDENCES", incid)
    dofs = "X1  X2  X3  X4  X5  X6" if opts.support == "fixed" else "X1  X2  X3"
    geom.section("/ RESTRAINTS", [f"{dofs}  " + "  ".join(chunk)
                                  for chunk in _chunks(_ranges(sorted(supports)))]
                 if supports else [])

    loads_text = None
    if beam_ids and (opts.dead_load or opts.live_load):
        lf = LoadsFile()
        for title, w in (("DEAD", opts.dead_load), ("LIVE", opts.live_load)):
            if w:
                case = lf.add_case(title)
                lf.beam_loads(case, [BeamLoad(kind="UNIF", direction="FX3", magnitude=-abs(w),
                                              global_axis=True, members=_ranges(beam_ids))])
        loads_text = lf.render()

    beams = [m for m in plan.members if m.kind == "beam"]
    walls = [m for m in plan.members if m.kind == "wall"]
    report = {
        "model": opts.model,
        "levels": levels,
        "nodes": len(coords),
        "beam_members": len(beam_ids),
        "column_members": len(column_ids),
        "wall_elements": len(quad_lines),
        "supports": len(supports),
        "properties": len(props),
        "detected": {
            "beams": len(beams), "walls": len(walls), "columns": len(plan.columns),
            "beam_depths_from_text": plan.texts_used,
            "beam_sections": sorted({(round(m.width, 3), round(m.depth, 3)) for m in beams}),
            "wall_thicknesses": sorted({round(m.width, 3) for m in walls}),
            "column_shapes": sorted({c.shape for c in plan.columns}),
        },
        "unpaired_lines": plan.unpaired,
        "warnings": plan.warnings,
        "not_generated": ["slab elements in contour spaces", "wall openings",
                          "L/T beam flanges", "rigid offsets for eccentric members"],
        "conventions": ("units KN/M; beams ANGLE 90 (local x2 vertical, H2 = depth); "
                        "columns from lower to upper node, ANGLE = plan angle of side H3"),
    }
    if not plan.members and not plan.columns:
        report["warnings"].append("no structural elements found with the given layer roles")
    return Model(geometry=geom.render(), loads=loads_text, report=report)


def convert(dwg: Drawing, opts: Options) -> Model:
    opts.validate()
    return build_model(analyse(dwg, opts), opts)

"""Slab element meshes in AutoSTRAP "spaces" (AutoSTRAP 2019 manual, 2.2 Slabs).

Documented rules applied here:

* a *space* is an area completely enclosed by beams, columns, walls and/or
  contour lines; element meshes are only created in spaces;
* openings must be completely enclosed by contour lines;
* spaces are closed automatically where lines are less than 2 cm apart;
* spaces smaller than the minimum element size are not created;
* element edges run parallel/perpendicular to the mesh direction angle
  (default: the X axis);
* elements on both sides of a space boundary share the nodes on it.

The mesh is a single conforming grid through every line end, junction and
column point, refined to the element size, so neighbouring spaces always share
boundary nodes (AutoSTRAP meshes each space uniformly; here one grid serves
all spaces). Only lines parallel or perpendicular to the mesh direction are
supported - other plans are reported, not guessed.

Opening rule (headless, since AutoSTRAP lets the user pick spaces): a space
bounded only by contour lines whose every neighbouring space is slab is an
opening; any space with a beam or wall on its boundary is slab.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

Point = tuple[float, float]
Line = tuple[Point, Point]

CLOSE_GAP = 0.02            # manual: spaces are closed if lines are < 2 cm apart


@dataclass
class Mesh:
    cells: list[tuple[Point, Point, Point, Point]]   # global corners, STRAP QUAD order
    nodes: list[Point]                                # all corners (global)
    spaces: int
    openings: int
    skipped_small: int
    small_elements: int
    warnings: list[str] = field(default_factory=list)
    # per slab space: rectangles (in the mesh frame) as global parallelograms
    # (corner, end of base line, end of height line) - for area loads
    areas: list[list[tuple[Point, Point, Point]]] = field(default_factory=list)


class Frame:
    """Rotation to/from the mesh direction."""

    def __init__(self, angle_deg: float) -> None:
        a = math.radians(angle_deg)
        self.c, self.s = math.cos(a), math.sin(a)

    def local(self, p: Point) -> Point:
        return (p[0] * self.c + p[1] * self.s, -p[0] * self.s + p[1] * self.c)

    def glob(self, p: Point) -> Point:
        return (p[0] * self.c - p[1] * self.s, p[0] * self.s + p[1] * self.c)


def _cluster(values: list[float], tol: float) -> list[float]:
    reps: list[float] = []
    group: list[float] = []
    for v in sorted(values):
        if group and v - group[-1] > tol:
            reps.append(sum(group) / len(group))
            group = []
        group.append(v)
    if group:
        reps.append(sum(group) / len(group))
    return reps


def _nearest(reps: list[float], v: float) -> float:
    lo, hi = 0, len(reps) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if reps[mid] < v:
            lo = mid + 1
        else:
            hi = mid
    best = reps[lo]
    if lo > 0 and abs(reps[lo - 1] - v) < abs(best - v):
        best = reps[lo - 1]
    return best


@dataclass
class Grid:
    """Mandatory lines after closing < 2 cm gaps, in mesh-local coordinates."""
    frame: Frame
    xs: list[float]
    ys: list[float]

    def snap(self, p: Point, tol: float = CLOSE_GAP) -> Point:
        q = self.frame.local(p)
        x, y = _nearest(self.xs, q[0]), _nearest(self.ys, q[1])
        return self.frame.glob((x if abs(x - q[0]) <= tol else q[0],
                                y if abs(y - q[1]) <= tol else q[1]))


def orientation(a: Point, b: Point, frame: Frame, tol: float = CLOSE_GAP) -> str | None:
    """'h' / 'v' in the mesh frame, or None for a skew line."""
    p, q = frame.local(a), frame.local(b)
    if abs(q[1] - p[1]) <= tol:
        return "h"
    if abs(q[0] - p[0]) <= tol:
        return "v"
    return None


def mandatory_grid(lines: list[Line], points: list[Point], frame: Frame) -> Grid:
    xs, ys = [], []
    for a, b in lines:
        for p in (frame.local(a), frame.local(b)):
            xs.append(p[0])
            ys.append(p[1])
    for p in points:
        q = frame.local(p)
        xs.append(q[0])
        ys.append(q[1])
    return Grid(frame, _cluster(xs, CLOSE_GAP), _cluster(ys, CLOSE_GAP))


def _refine(reps: list[float], size: float) -> list[float]:
    out = reps[:1]
    for a, b in zip(reps, reps[1:]):
        n = max(1, math.ceil((b - a) / size - 1e-9))
        out += [a + (b - a) * k / n for k in range(1, n + 1)]
    return out


def _crosses(p: Point, q: Point, x0: float, y0: float, x1: float, y1: float) -> bool:
    """Segment p-q passes through the inside of the box (Liang-Barsky)."""
    eps = 1e-9
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for pk, qk in ((-dx, p[0] - x0 - eps), (dx, x1 - p[0] - eps),
                   (-dy, p[1] - y0 - eps), (dy, y1 - p[1] - eps)):
        if abs(pk) < 1e-15:
            if qk < 0:
                return False
            continue
        r = qk / pk
        if pk < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return False
    return t1 - t0 > 1e-9


def mesh_spaces(grid: Grid, members: list[Line], contours: list[Line],
                size: float, min_size: float, skew: list[Line] = ()) -> Mesh:
    """Mesh every space. ``members``/``contours`` must already be snapped to the
    grid. Spaces that a ``skew`` line (not parallel/perpendicular to the mesh)
    passes through are left without elements; all other spaces are meshed."""
    fr = grid.frame
    xs, ys = _refine(grid.xs, size), _refine(grid.ys, size)
    nx, ny = len(xs) - 1, len(ys) - 1
    ix = {round(v, 9): k for k, v in enumerate(xs)}
    iy = {round(v, 9): k for k, v in enumerate(ys)}
    blocked: dict[tuple[str, int, int], str] = {}     # edge -> 'm' (member) / 'c' (contour)

    def block(a: Point, b: Point, kind: str) -> None:
        p, q = fr.local(a), fr.local(b)
        if orientation(a, b, fr) == "h":
            j = iy.get(round(_nearest(ys, p[1]), 9))
            lo, hi = sorted((p[0], q[0]))
            for i in range(nx):
                if xs[i] >= lo - 1e-6 and xs[i + 1] <= hi + 1e-6:
                    key = ("h", i, j)
                    if blocked.get(key) != "m":
                        blocked[key] = kind
        else:
            i = ix.get(round(_nearest(xs, p[0]), 9))
            lo, hi = sorted((p[1], q[1]))
            for j in range(ny):
                if ys[j] >= lo - 1e-6 and ys[j + 1] <= hi + 1e-6:
                    key = ("v", i, j)
                    if blocked.get(key) != "m":
                        blocked[key] = kind

    for a, b in members:
        block(a, b, "m")
    for a, b in contours:
        block(a, b, "c")

    def sides(i: int, j: int):
        yield (i, j - 1), ("h", i, j)
        yield (i, j + 1), ("h", i, j + 1)
        yield (i - 1, j), ("v", i, j)
        yield (i + 1, j), ("v", i + 1, j)

    region = [[-1] * ny for _ in range(nx)]
    info: list[dict] = []
    for i0 in range(nx):
        for j0 in range(ny):
            if region[i0][j0] >= 0:
                continue
            rid = len(info)
            r = {"cells": [], "out": False, "kinds": set(), "next": set()}
            info.append(r)
            region[i0][j0] = rid
            todo = deque([(i0, j0)])
            while todo:
                i, j = todo.popleft()
                r["cells"].append((i, j))
                for (ni, nj), edge in sides(i, j):
                    kind = blocked.get(edge)
                    inside = 0 <= ni < nx and 0 <= nj < ny
                    if kind:
                        r["kinds"].add(kind)
                        if inside:
                            r["next"].add((ni, nj))
                        else:
                            r["next"].add(None)          # outside the drawing
                    elif not inside:
                        r["out"] = True
                    elif region[ni][nj] < 0:
                        region[ni][nj] = rid
                        todo.append((ni, nj))
    for r in info:
        r["next"] = {-1 if c is None else region[c[0]][c[1]] for c in r["next"]}
    skew_regions: set[int] = set()
    for a, b in skew:
        p, q = fr.local(a), fr.local(b)
        lo_x, hi_x = sorted((p[0], q[0]))
        lo_y, hi_y = sorted((p[1], q[1]))
        for i in range(nx):
            if xs[i + 1] < lo_x or xs[i] > hi_x:
                continue
            for j in range(ny):
                if ys[j + 1] < lo_y or ys[j] > hi_y:
                    continue
                if _crosses(p, q, xs[i], ys[j], xs[i + 1], ys[j + 1]):
                    skew_regions.add(region[i][j])

    status: dict[int, str] = {-1: "out"}
    for k, r in enumerate(info):
        r["next"].discard(k)
        if r["out"]:
            status[k] = "out"
        elif "m" in r["kinds"]:
            status[k] = "slab"
    changed = True
    while changed:
        changed = False
        for k, r in enumerate(info):
            if k in status:
                continue
            ns = [status.get(n) for n in r["next"]]
            if "out" in ns:
                status[k] = "slab"
            elif ns and all(s is not None for s in ns):
                status[k] = "opening" if all(s == "slab" for s in ns) else "slab"
            else:
                continue
            changed = True
    for k in range(len(info)):
        status.setdefault(k, "slab")

    cells, nodes, seen, areas = [], [], set(), []
    spaces = openings = skipped = small = 0
    skew_skipped = 0
    for k, r in enumerate(info):
        if status[k] == "opening":
            openings += 1
        if status[k] != "slab":
            continue
        if k in skew_regions:
            skew_skipped += 1
            continue
        i_lo = min(i for i, _ in r["cells"])
        i_hi = max(i for i, _ in r["cells"]) + 1
        j_lo = min(j for _, j in r["cells"])
        j_hi = max(j for _, j in r["cells"]) + 1
        if min(xs[i_hi] - xs[i_lo], ys[j_hi] - ys[j_lo]) < min_size - 1e-9:
            skipped += 1
            continue
        spaces += 1
        areas.append([(fr.glob((xs[a], ys[b])), fr.glob((xs[c], ys[b])), fr.glob((xs[a], ys[d])))
                      for a, c, b, d in _rectangles(r["cells"])])
        for i, j in sorted(r["cells"], key=lambda c: (c[1], c[0])):
            if min(xs[i + 1] - xs[i], ys[j + 1] - ys[j]) < min_size - 1e-9:
                small += 1
            quad = tuple(fr.glob(p) for p in ((xs[i], ys[j]), (xs[i + 1], ys[j]),
                                              (xs[i], ys[j + 1]), (xs[i + 1], ys[j + 1])))
            cells.append(quad)
            for p in quad:
                key = (round(p[0], 6), round(p[1], 6))
                if key not in seen:
                    seen.add(key)
                    nodes.append(p)
    warnings = []
    if skew_skipped:
        warnings.append(f"{skew_skipped} space(s) crossed or bounded by lines that are not "
                        "parallel/perpendicular to the mesh direction were not meshed; set "
                        "slab_mesh_angle for them or create those slabs in STRAP")
    if skipped:
        warnings.append(f"{skipped} space(s) smaller than the minimum element size "
                        f"({min_size} m) were not meshed (manual: such spaces are not created)")
    if small:
        warnings.append(f"{small} slab element(s) have a side below the minimum element size: "
                        "lines in the drawing are closer than that - check the mesh")
    return Mesh(cells, nodes, spaces, openings, skipped, small, warnings, areas)


def _rectangles(cells: list[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    """Cover grid cells with few rectangles (i0, i1, j0, j1), half-open:
    runs along each row, then identical runs in consecutive rows merged."""
    rows: dict[int, list[int]] = {}
    for i, j in cells:
        rows.setdefault(j, []).append(i)
    runs: list[tuple[int, int, int]] = []
    for j, ii in rows.items():
        ii.sort()
        start = prev = ii[0]
        for i in ii[1:] + [None]:
            if i is not None and i == prev + 1:
                prev = i
                continue
            runs.append((start, prev + 1, j))
            if i is not None:
                start = prev = i
    open_: dict[tuple[int, int], list[int]] = {}
    out = []
    for i0, i1, j in sorted(runs, key=lambda r: (r[2], r[0])):
        cur = open_.get((i0, i1))
        if cur and cur[1] == j:
            cur[1] = j + 1
        else:
            if cur:
                out.append((i0, i1, cur[0], cur[1]))
            open_[(i0, i1)] = [j, j + 1]
    out += [(i0, i1, a, b) for (i0, i1), (a, b) in open_.items()]
    return out

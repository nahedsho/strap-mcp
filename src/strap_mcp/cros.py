"""CroSec parametric section catalog (``crosec.atr``) and section properties.

``crosec.atr`` (plain text, shipped with CroSec) defines every parametric shape
CroSec offers. Grammar, derived from the file and checked against all 30 shapes:

    /Sections                 index: "name@small.bmp" lines, then /end
    name@big.bmp              one block per shape
    /param                    internal = user label   (e.g. "A = Bf")
    /Vars                     derived values           (e.g. "E = (A - B) / 2")
    /Check                    pairs: condition line, message line; the message
                              applies when the condition is TRUE
    /Definition               outline as RELATIVE moves "dx,dy" from (0,0);
                              "@JUMP" closes the contour (pen returns to its
                              start point); the next move is pen-up and starts a
                              new contour. First contour = solid, later = holes.
    /Dimlines                 (some shapes) display dimension lines between vertex
                              indices — kept as metadata, not geometry
    /end

Expressions use + - * / and parentheses; ``sin``/``cos``/``tan`` take
**degrees** ("The angle should be < 270 degrees", ``cos(60)``).

Expressions are evaluated with a whitelisted AST walker — never ``eval``.

Section properties are computed from the resulting polygons (exact for
polygons; CroSec's "Circle (app.)" is itself a polygon approximation). The
torsional constant J is not computed (not a polygon integral); STRAP's own
AutoSTRAP transfer also uses J = 0 for CROSEC sections.
"""

from __future__ import annotations

import ast
import math
import operator
from dataclasses import dataclass, field
from pathlib import Path

_FUNCS = {
    "sin": lambda d: math.sin(math.radians(d)),
    "cos": lambda d: math.cos(math.radians(d)),
    "tan": lambda d: math.tan(math.radians(d)),
    "sqrt": math.sqrt,
}
_BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub,
           ast.Mult: operator.mul, ast.Div: operator.truediv}
_CMPOPS = {ast.Lt: operator.lt, ast.Gt: operator.gt, ast.LtE: operator.le,
           ast.GtE: operator.ge}


class ExpressionError(ValueError):
    pass


def evaluate(expr: str, names: dict[str, float]) -> float | bool:
    """Evaluate a CroSec expression or comparison. Names are case-insensitive."""
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"bad expression {expr!r}") from exc
    upper = {k.upper(): v for k, v in names.items()}

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            key = node.id.upper()
            if key not in upper:
                raise ExpressionError(f"unknown name {node.id!r} in {expr!r}")
            return upper[key]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = walk(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _BINOPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id.lower() in _FUNCS and len(node.args) == 1 and not node.keywords:
            return _FUNCS[node.func.id.lower()](walk(node.args[0]))
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMPOPS:
            return _CMPOPS[type(node.ops[0])](walk(node.left), walk(node.comparators[0]))
        raise ExpressionError(f"unsupported syntax in {expr!r}")

    try:
        return walk(tree)
    except ZeroDivisionError as exc:
        raise ExpressionError(f"division by zero in {expr!r}") from exc


@dataclass
class Shape:
    name: str
    bitmap: str
    params: list[tuple[str, str]] = field(default_factory=list)    # (internal, label)
    vars: list[tuple[str, str]] = field(default_factory=list)      # (name, expression)
    checks: list[tuple[str, str]] = field(default_factory=list)    # (condition, message)
    definition: list[str] = field(default_factory=list)            # raw moves / @JUMP
    extras: dict[str, list[str]] = field(default_factory=dict)     # e.g. /Dimlines (display)

    @property
    def labels(self) -> list[str]:
        return [label for _, label in self.params]

    def info(self) -> dict:
        return {"name": self.name, "parameters": self.labels,
                "checks": [msg for _, msg in self.checks],
                "contours": 1 + sum(1 for ln in self.definition if ln.upper() == "@JUMP")
                - (1 if self.definition and self.definition[0].upper() == "@JUMP" else 0)}

    # --- evaluation -------------------------------------------------------------
    def resolve(self, dims: dict[str, float]) -> dict[str, float]:
        """Map user dims (by label or internal name) to internal names + vars."""
        given = {k.upper(): float(v) for k, v in dims.items()}
        names: dict[str, float] = {}
        missing = []
        for internal, label in self.params:
            if label.upper() in given:
                names[internal] = given[label.upper()]
            elif internal.upper() in given:
                names[internal] = given[internal.upper()]
            else:
                missing.append(label)
        if missing:
            raise ValueError(f"{self.name}: missing dimensions {missing}")
        for name, expr in self.vars:
            names[name] = float(evaluate(expr, names))
        return names

    def check(self, names: dict[str, float]) -> list[str]:
        return [msg for cond, msg in self.checks if evaluate(cond, names)]

    def contours(self, names: dict[str, float]) -> list[list[tuple[float, float]]]:
        contours: list[list[tuple[float, float]]] = []
        x = y = 0.0
        current: list[tuple[float, float]] = [(x, y)]
        jump = False
        for line in self.definition:
            if line.upper() == "@JUMP":
                if len(current) > 2:
                    contours.append(current)
                # Closing a contour returns the pen to its start point; the
                # pen-up move is relative to that (gives symmetric void layouts
                # in the deck sections, unlike "relative to the last vertex").
                x, y = current[0]
                jump = True
                continue
            dx_s, dy_s = _split_move(line)
            x += float(evaluate(dx_s, names))
            y += float(evaluate(dy_s, names))
            if jump:
                current = [(x, y)]
                jump = False
            else:
                current.append((x, y))
        if len(current) > 2:
            contours.append(current)
        return [_drop_closing_point(c) for c in contours]


def _split_move(line: str) -> tuple[str, str]:
    depth = 0
    for i, ch in enumerate(line):
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            return line[:i], line[i + 1:]
    raise ExpressionError(f"move must be 'dx,dy': {line!r}")


def _drop_closing_point(c: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(c) > 1 and math.isclose(c[0][0], c[-1][0], abs_tol=1e-9) \
            and math.isclose(c[0][1], c[-1][1], abs_tol=1e-9):
        return c[:-1]
    return c


# --- catalog parsing ----------------------------------------------------------
def parse_catalog(text: str) -> dict[str, Shape]:
    shapes: dict[str, Shape] = {}
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n")]
    i = 0
    # Skip the /Sections index block.
    if lines and lines[0].lower() == "/sections":
        while i < len(lines) and lines[i].lower() != "/end":
            i += 1
        i += 1
    shape: Shape | None = None
    block = None
    pending_check: str | None = None
    for line in lines[i:]:
        if not line:
            continue
        low = line.lower()
        if low == "/end":
            if shape is not None:
                shapes[shape.name] = shape
            shape, block, pending_check = None, None, None
            continue
        if low.startswith("/"):
            block = low[1:]
            if shape is not None and block not in ("param", "vars", "check", "definition"):
                shape.extras.setdefault(line[1:], [])
            continue
        if shape is None:
            name, _, bitmap = line.partition("@")
            shape = Shape(name=name.strip(), bitmap=bitmap.strip())
            continue
        if block in ("param", "vars"):
            left, _, right = line.partition("=")
            pair = (left.strip(), right.strip())
            (shape.params if block == "param" else shape.vars).append(pair)
        elif block == "check":
            if pending_check is None:
                pending_check = line
            else:
                shape.checks.append((pending_check, line))
                pending_check = None
        elif block == "definition":
            shape.definition.append(line)
        elif block is not None:
            key = next(k for k in shape.extras if k.lower() == block)
            shape.extras[key].append(line)
    return shapes


def read_catalog(path: Path) -> dict[str, Shape]:
    return parse_catalog(path.read_bytes().decode("latin-1"))


def find_shape(shapes: dict[str, Shape], name: str) -> Shape:
    for key, shape in shapes.items():
        if key.lower() == name.strip().lower():
            return shape
    raise KeyError(f"unknown CroSec shape {name!r}; available: {sorted(shapes)}")


# --- section properties ---------------------------------------------------------
def polygon_integrals(pts: list[tuple[float, float]]) -> tuple[float, float, float, float, float, float]:
    """(A, Sx, Sy, Ixx, Iyy, Ixy) about the origin, oriented counter-clockwise.

    Sx = ∫y dA, Sy = ∫x dA (first moments).
    """
    a = sx = sy = ixx = iyy = ixy = 0.0
    n = len(pts)
    for k in range(n):
        x0, y0 = pts[k]
        x1, y1 = pts[(k + 1) % n]
        c = x0 * y1 - x1 * y0
        a += c
        sy += (x0 + x1) * c
        sx += (y0 + y1) * c
        ixx += (y0 * y0 + y0 * y1 + y1 * y1) * c
        iyy += (x0 * x0 + x0 * x1 + x1 * x1) * c
        ixy += (x0 * y1 + 2 * x0 * y0 + 2 * x1 * y1 + x1 * y0) * c
    vals = (a / 2, sx / 6, sy / 6, ixx / 12, iyy / 12, ixy / 24)
    return tuple(-v for v in vals) if vals[0] < 0 else vals  # normalise to CCW


def section_properties(contours: list[list[tuple[float, float]]]) -> dict:
    """Area, centroid, centroidal and principal moments, elastic moduli.

    First contour is solid, the rest are holes (CroSec convention).
    """
    if not contours:
        raise ValueError("shape produced no contour")
    tot = [0.0] * 6
    for idx, pts in enumerate(contours):
        sign = 1.0 if idx == 0 else -1.0
        for j, v in enumerate(polygon_integrals(pts)):
            tot[j] += sign * v
    area, s_x, s_y, ixx, iyy, ixy = tot
    if area <= 0:
        raise ValueError("non-positive net area (holes larger than the solid?)")
    cx, cy = s_y / area, s_x / area
    ix = ixx - area * cy * cy
    iy = iyy - area * cx * cx
    pxy = ixy - area * cx * cy
    mean, rad = (ix + iy) / 2, math.hypot((ix - iy) / 2, pxy)
    xs = [p[0] for c in contours for p in c]
    ys = [p[1] for c in contours for p in c]
    top, bot = max(ys) - cy, cy - min(ys)
    right, left = max(xs) - cx, cx - min(xs)
    return {
        "area": area,
        "centroid": {"x": cx, "y": cy},
        "bounding_box": {"width": max(xs) - min(xs), "height": max(ys) - min(ys)},
        "Ix": ix, "Iy": iy, "Ixy": pxy,
        "I_principal_max": mean + rad, "I_principal_min": mean - rad,
        "principal_angle_deg": math.degrees(0.5 * math.atan2(-2 * pxy, ix - iy)),
        "Sx_top": ix / top if top > 0 else None,
        "Sx_bottom": ix / bot if bot > 0 else None,
        "Sy_right": iy / right if right > 0 else None,
        "Sy_left": iy / left if left > 0 else None,
        "J": None,
    }


def _inside(pt: tuple[float, float], poly: list[tuple[float, float]], tol: float) -> bool:
    """Point in polygon (ray casting); points within ``tol`` of an edge count as inside."""
    x, y = pt
    n = len(poly)
    inside = False
    for k in range(n):
        (x0, y0), (x1, y1) = poly[k], poly[(k + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / seg2))
        if math.hypot(x - (x0 + t * dx), y - (y0 + t * dy)) <= tol:
            return True
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * dx / dy:
            inside = not inside
    return inside


def geometry_errors(contours: list[list[tuple[float, float]]]) -> list[str]:
    """Problems the catalog's own /Check rules do not catch (e.g. negative lengths
    that fold the outline, holes outside the solid)."""
    errors = []
    outer = contours[0]
    xs = [p[0] for p in outer]
    ys = [p[1] for p in outer]
    tol = 1e-9 * max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    if polygon_integrals(outer)[0] <= tol:
        errors.append("outline has no area (check dimensions)")
    for i, hole in enumerate(contours[1:], start=1):
        if not all(_inside(pt, outer, tol) for pt in hole):
            errors.append(f"hole {i} is not inside the outline (check dimensions)")
    return errors


def evaluate_shape(shape: Shape, dims: dict[str, float]) -> dict:
    names = shape.resolve(dims)
    errors = shape.check(names)
    out: dict = {"shape": shape.name, "dimensions": {k: float(v) for k, v in dims.items()},
                 "check_errors": errors}
    if errors:
        return out
    contours = shape.contours(names)
    out["contours"] = [[(round(x, 10), round(y, 10)) for x, y in c] for c in contours]
    if not contours:
        out["check_errors"] = ["shape produced no outline"]
        return out
    out["check_errors"] = geometry_errors(contours)
    if out["check_errors"]:
        return out
    out["properties"] = section_properties(contours)
    return out

"""Builder for STRAP batch *load* files.

The file starts with ``ASCII``, then one or more load cases. Each case has a
**title line**, load sections, and ``/ END``; the file ends with ``/ END STATIC``.
Grammar from the Command Mode manual (``strcm.chm``); see
``research/COMMAND_REFERENCE.md``.
"""

from __future__ import annotations

from pathlib import Path

from .lenient import Lenient

# --- Documented section headers (batch-load file) -----------------------------
BEAM_LOADS = "/ BEAM LOADS"
JOINT_LOADS = "/ JOINT LOADS"
DISPLACEMENTS = "/ DISPLACEMENTS"
PRESSURE = "/ PRESSURE"
LOAD_COMBINATIONS = "/ LOAD COMBINATIONS"    # Command Mode uses "/ COMBINATION"
GLOBAL_LOADS = "/ GLOBAL LOADS"
END = "/ END"
END_STATIC = "/ END STATIC"


# --- Typed input models -------------------------------------------------------
class BeamLoad(Lenient):
    """A beam load. ``kind`` = UNIF/U, SELF, CONC, DIST, TEMP, ..."""

    ALIASES = {"members": ("member", "beams", "beam", "list", "elements"),
               "magnitude": ("value", "w", "load"),
               "global_axis": ("global", "glob")}

    kind: str = "UNIF"
    direction: str = "FX3"        # FX1/FX2/FX3, or X1..X3 for local
    magnitude: float | None = None  # None -> omit (e.g. SELF weight)
    global_axis: bool = False     # emit GLOB/GLOBAL
    members: list[int | str] = []   # ints and/or range strings like "11 TO 15"
    # Point / partial loads (strcm.chm "Beam loads - concentrated / linear"):
    # values a1..an then XP|FR then d1..dn. d1 = distance from JA to the first
    # point, d2.. = lengths between points (max 5 points). Live check pending:
    # "P GLOB FX3 -2.0 XP 1.5 B 1", "DIST GLOB FX3 -1.0 -2.0 XP 1.0 2.0 B 2".
    values: list[float] = []
    positions: list[float] = []
    position_mode: str = "XP"     # XP absolute lengths, FR fractions of the beam


class JointLoad(Lenient):
    """A joint load: ``FX2  -0.8  N  10 12``."""

    ALIASES = {"nodes": ("node", "joints", "list"), "magnitude": ("value", "load")}

    direction: str = "FX2"
    magnitude: float = 0.0
    nodes: list[int | str] = []


class SupportDisplacement(Lenient):
    """A prescribed displacement: ``DX3  -0.01  N  1``."""

    ALIASES = {"nodes": ("node", "joints", "list")}

    direction: str = "DX3"
    value: float = 0.0
    nodes: list[int | str] = []


class Pressure(Lenient):
    """Element pressure: ``3.00  EL  1 TO 25``."""

    ALIASES = {"elements": ("element", "list", "members"),
               "magnitude": ("value", "load"), "global_axis": ("global", "glob")}

    magnitude: float = 0.0
    elements: list[int | str] = []
    direction: str | None = None
    global_axis: bool = False


class GlobalLoad(Lenient):
    """A global area load (strcm.chm "Parallelogram area global load"):
    ``DIST  load  COORD  x1 y1  P  x2 y2  P  x3 y3  BEAM|ELEM|JOINT`` where
    (x1,y1) is a corner, (x2,y2) the end of the base line, (x3,y3) the end of
    the height line. ``apply='BEAM'`` makes STRAP itself distribute the load to
    the surrounding beams (under ``GLOB X3``). Live check pending."""

    ALIASES = {"magnitude": ("value", "load"), "corners": ("points", "coords"),
               "apply": ("as", "to")}

    magnitude: float = 0.0
    corners: list[list[float]] = []      # [[x1,y1],[x2,y2],[x3,y3]]
    apply: str = "BEAM"                  # BEAM | ELEM | JOINT
    elements: list[int | str] = []       # optional LIST of members it may act on


class Combination(Lenient):
    """A load combination: pairs of (load-case number, factor)."""

    factors: list[tuple[int, float]] = []


# --- Line builders ------------------------------------------------------------
def beam_load_line(load: BeamLoad) -> str:
    parts = [load.kind.upper()]
    if load.global_axis:
        parts.append("GLOB")
    parts.append(load.direction)
    if load.values:
        if len(load.values) != len(load.positions) or len(load.values) > 5:
            raise ValueError("point/partial beam load: give the same number of values and "
                             "positions (at most 5)")
        if load.position_mode.upper() not in ("XP", "FR"):
            raise ValueError("position_mode must be XP (lengths) or FR (fractions)")
        parts += [_n(v) for v in load.values] + [load.position_mode.upper()]
        parts += [_n(d) for d in load.positions]
    elif load.magnitude is not None:
        parts.append(_n(load.magnitude))
    parts.append("B")
    parts.extend(str(m) for m in load.members)
    return "  ".join(parts)


def joint_load_line(load: JointLoad) -> str:
    return f"{load.direction}  {_n(load.magnitude)}  N  " + "  ".join(str(n) for n in load.nodes)


def displacement_line(d: SupportDisplacement) -> str:
    return f"{d.direction}  {_n(d.value)}  N  " + "  ".join(str(n) for n in d.nodes)


def pressure_line(p: Pressure) -> str:
    parts = []
    if p.direction:
        parts.append(p.direction)
        if p.global_axis:
            parts.append("GL")      # as STRAP writes it ("FX3P GL -1.1 E ..."); accepted live
    parts.append(_n(p.magnitude))
    parts.append("EL")
    parts.extend(str(e) for e in p.elements)
    return "  ".join(parts)


def global_load_line(g: GlobalLoad) -> str:
    if len(g.corners) != 3 or any(len(c) != 2 for c in g.corners):
        raise ValueError("global area load: corners = [[x1,y1],[x2,y2],[x3,y3]] (corner, end "
                         "of base line, end of height line)")
    if g.apply.upper() not in ("BEAM", "ELEM", "JOINT"):
        raise ValueError("global area load: apply must be BEAM, ELEM or JOINT")
    (x1, y1), (x2, y2), (x3, y3) = g.corners
    s = (f"DIST  {_n(g.magnitude)}  COORD  {_n(x1)}  {_n(y1)}  P  {_n(x2)}  {_n(y2)}"
         f"  P  {_n(x3)}  {_n(y3)}  {g.apply.upper()}")
    if g.elements:
        s += "  " + "  ".join(str(e) for e in g.elements)
    return s


def combination_line(c: Combination) -> str:
    return "  ".join(f"{case}  {_n(factor)}" for case, factor in c.factors)


class LoadsFile:
    """An ordered list of load cases rendered to a batch-load file."""

    def __init__(self) -> None:
        self._cases: list[list[str]] = []   # each case is a list of lines

    def add_case(self, title: str) -> list[str]:
        case: list[str] = [title]
        self._cases.append(case)
        return case

    def add(self, case: list[str], header: str, lines: list[str] | str) -> None:
        if isinstance(lines, str):
            lines = lines.splitlines()
        body = [ln for ln in lines if ln.strip()]
        if body:
            case.append(header)
            case.extend(body)

    # --- typed convenience ----------------------------------------------------
    def beam_loads(self, case: list[str], loads: list[BeamLoad]) -> None:
        self.add(case, BEAM_LOADS, [beam_load_line(l) for l in loads])

    def joint_loads(self, case: list[str], loads: list[JointLoad]) -> None:
        self.add(case, JOINT_LOADS, [joint_load_line(l) for l in loads])

    def displacements(self, case: list[str], ds: list[SupportDisplacement]) -> None:
        self.add(case, DISPLACEMENTS, [displacement_line(d) for d in ds])

    def pressures(self, case: list[str], ps: list[Pressure]) -> None:
        self.add(case, PRESSURE, [pressure_line(p) for p in ps])

    def global_loads(self, case: list[str], loads: list[GlobalLoad],
                     axis: str = "X3", level: float | None = None) -> None:
        """``/ GLOBAL LOADS`` + ``GLOB X3 (LEVEL h)`` + area loads."""
        if loads:
            head = f"GLOB  {axis.upper()}" + (f"  LEVEL  {_n(level)}" if level is not None else "")
            self.add(case, GLOBAL_LOADS, [head] + [global_load_line(g) for g in loads])

    def combination(self, case: list[str], comb: Combination) -> None:
        self.add(case, LOAD_COMBINATIONS, [combination_line(comb)])

    # --- rendering -----------------------------------------------------------
    def render(self) -> str:
        if not self._cases:
            raise ValueError("no load cases defined; a load file needs at least one case")
        parts = ["ASCII"]
        for i, case in enumerate(self._cases):
            parts.extend(case)
            # The last load case must not have a "/ END" before "/ END STATIC":
            # its terminator IS "/ END STATIC".
            if i == len(self._cases) - 1:
                parts.append(END_STATIC)
            else:
                parts.append(END)
        return "\n".join(parts) + "\n"

    def write(self, path) -> None:
        # Windows line endings (matches ATIR's own demo files).
        Path(path).write_text(self.render(), encoding="ascii", newline="\r\n")


def _n(v: float) -> str:
    return f"{v:g}"

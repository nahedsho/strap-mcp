"""Builder for STRAP batch *geometry* files (``GEOINnnn.DAT`` format).

The grammar here is extracted from the Command Mode manual (``strcm.chm``) and
matches what STRAP logs to ``GEOINnnn.DAT`` and what STBatch's ``GEOM <file>``
accepts. The file starts with ``REPLACE`` or ``ADD`` and is a sequence of
``/ HEADER`` sections whose body is one command per line.

Every header name and line format below is documented (see
``research/COMMAND_REFERENCE.md``). This module is intentionally thin: the file
format *is* a command script, so :meth:`GeometryFile.section` accepts raw lines
for full power, while the typed helpers emit correct lines for the common cases.
"""

from __future__ import annotations

from pathlib import Path

from .lenient import Lenient

# --- Documented section headers ----------------------------------------------
# Canonical *batch-file* headers (what STBatch's ``GEOM`` file reads), from the
# manual's "Batch mode - geometry" chapter (appendix). The Command Mode dialect
# uses different spellings (see research/COMMAND_REFERENCE.md) that the batch
# parser also accepts, but these are the canonical ones.
JOINT_COORDINATES = "/ JOINT COORDINATES"
RESTRAINTS = "/ RESTRAINTS"
PROPERTY_NUMBER = "/ PROPERTY NUMBER"          # assign property -> members
BEAM_END_RELEASES = "/ BEAM END RELEASES"      # member end releases
MEMBER_INCIDENCES = "/ MEMBER INCIDENCES"
MATERIAL = "/ MATERIAL"                         # named refs + VALUE user materials
PROPERTY_DEFINITION = "/ PROPERTY DEFINITION"   # define sections
SPRINGS = "/ SPRINGS"
SOLIDS = "/ SOLIDS"                             # Command Mode only (not in batch list)
DUPLICATE_A_BLOCK = "/ DUPLICATE A BLOCK"
UNITS = "/ UNITS"                               # "/ UNITS force length" (model units)

#: 2-D model declaration: a ``COORD 2`` line under / JOINT COORDINATES.
COORD_2D = "COORD 2"

#: DOF codes used in restraints.
DOF = ("X1", "X2", "X3", "X4", "X5", "X6")


# --- Typed input models -------------------------------------------------------
class Joint(Lenient):
    """A single node: ``no  x  y  z``."""

    ALIASES = {"no": ("n", "id", "node", "number", "joint")}

    no: int
    x: float
    y: float
    z: float = 0.0


class Member(Lenient):
    """A beam incidence: ``no  ja  jb  [JC jc]  [ANGLE a]``."""

    ALIASES = {"no": ("n", "id", "number", "beam", "member"),
               "ja": ("n1", "start", "i", "node_a", "a"),
               "jb": ("n2", "end", "j", "node_b", "b"),
               "angle": ("beta",)}

    no: int
    ja: int
    jb: int
    jc: int | None = None          # local axis toward node jc
    angle: float | None = None     # beta angle


class Element(Lenient):
    """A plate element: 4 nodes -> under ``QUAD``, 3 nodes -> under ``TRIANGLE``
    (headers from strcm.chm "Member incidences"; QUAD as in STRAP's own GEOIN,
    TRIANGLE live check pending).

    QUAD node order: n1/n4 and n2/n3 are diagonally opposite corners, e.g.
    (x0,y0) (x1,y0) (x0,y1) (x1,y1) - the order STRAP itself writes. Local x1
    runs n1->n2, x2 towards n3."""

    ALIASES = {"no": ("n", "id", "number", "element"),
               "nodes": ("corners", "incidences", "list")}

    no: int
    nodes: list[int] = []


class Restraint(Lenient):
    """A restraint: ``X1 X2 X6  node1 node2 ...``.

    ``nodes`` may mix integers and range strings like ``"1 TO 7"``.
    """

    ALIASES = {"codes": ("dofs", "dof", "fixed"), "nodes": ("node", "joints", "list")}

    codes: list[str] = ["X1", "X2", "X3"]
    nodes: list[int | str] = []


class Spring(Lenient):
    """A node spring: ``S3  stiffness  node1 ...``."""

    ALIASES = {"nodes": ("node", "joints", "list"), "stiffness": ("k", "value")}

    direction: int = 3             # 1..6 -> S1..S6
    stiffness: float = 0.0
    nodes: list[int | str] = []


class Material(Lenient):
    """A material: a named reference (``/ MATERIALS TABLE``) or a user-defined
    material (``/ MATERIAL`` + ``VALUE ...``) when ``e`` is given."""

    name: str
    e: float | None = None
    density: float | None = None
    pr: float | None = None
    temp: float | None = None


class Property(Lenient):
    """A section definition line in ``/ PROPERTIES TABLE``.

    One of ``kind`` shapes applies:
    ``RECT``/``PIPE`` (computed), ``TAB`` (steel table), ``THICK`` (plate),
    ``A`` (explicit area/inertia), or ``raw`` (full line).
    """

    ALIASES = {"no": ("n", "id", "number", "group")}

    no: int
    kind: str = "RECT"
    h2: float | None = None          # RECT depth / PIPE diameter
    h3: float | None = None          # RECT width
    t1: float | None = None          # PIPE thickness
    table: str | None = None         # TAB table name (IPE, UB, ...)
    section: str | None = None       # TAB section (e.g. "180")
    axis: str | None = None          # TAB axis (I2/I3)
    thickness: float | None = None   # THICK
    a: float | None = None           # explicit area
    i: float | None = None           # explicit inertia
    mat: int | None = None           # material number override
    raw: str | None = None           # full hand-written line
    # kind="COMP": computed compound section (strcm "Compute" topics)
    shape: str | None = None         # RECT L T I PIPE TUBE CIRC U
    dims: dict[str, float] = {}      # H2 H3 T1..T5 L1..L3 (see COMP_SHAPES)
    j: float | None = None           # torsional constant override
    sf: float | None = None          # shear factor (plane models)
    sf2: float | None = None         # shear factor, local x2
    sf3: float | None = None         # shear factor, local x3
    rotate: bool = False             # ROTATE (T, I, U in plane frames)


#: Dimension keywords allowed / required per COMP shape, in manual order
#: (strcm.chm com_prop_comp_*).
COMP_SHAPES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "RECT": (("H2", "H3"), ("H2",)),
    "L": (("H2", "H3", "T1", "T2"), ("H2", "T1")),
    "T": (("H2", "H3", "T1", "T2", "T3", "L1"), ("H2", "T1")),
    "I": (("H2", "H3", "T1", "T2", "T3", "T4", "T5", "L1", "L2", "L3"), ("H2", "T1")),
    "PIPE": (("H2", "T1"), ("H2", "T1")),
    "TUBE": (("H2", "H3", "T1"), ("H2", "T1")),
    "CIRC": (("H2",), ("H2",)),
    "U": (("H2", "H3", "T1", "T2", "T3", "L1"), ("H2", "T1")),
}
_ROTATABLE = frozenset({"T", "I", "U"})


class Copy(Lenient):
    """A translated block copy under ``/ DUPLICATE A BLOCK``:
    ``COPY n1 TO x1 x2 x3 ELEM inc NODE ninc LIST ...`` (or ``TO N n2`` to land
    the reference node on an existing node)."""

    ALIASES = {"nodes": ("list", "node")}

    ref_node: int
    to: tuple[float, float, float] | None = None
    to_node: int | None = None
    elem_inc: int
    node_inc: int
    nodes: list[int | str]


class Release(Lenient):
    """A beam end release: ``MA MB  m1 m2 ...``."""

    ALIASES = {"members": ("member", "beams", "list")}

    ends: list[str] = ["MA", "MB"]
    members: list[int | str] = []


# --- Line builders (correct command syntax) -----------------------------------
def joint_line(j: Joint, coord2d: bool = False) -> str:
    """A single node: ``no  x  y  [z]`` — z is omitted when ``coord2d``."""
    if coord2d:
        return f"{j.no}  {_n(j.x)}  {_n(j.y)}"
    return f"{j.no}  {_n(j.x)}  {_n(j.y)}  {_n(j.z)}"


def joint_range(n1: int, x1: float, y1: float, z1: float,
                n2: int, x2: float, y2: float, z2: float,
                mode: str = "EQ", coord2d: bool = False, **kw: object) -> str:
    """A generated node range: ``n1 x1 y1 [z1] TO n2 x2 y2 [z2] <mode> [kw]`` —
    the z coordinates are omitted when ``coord2d``."""
    if coord2d:
        s = f"{n1}  {_n(x1)}  {_n(y1)}  TO  {n2}  {_n(x2)}  {_n(y2)}"
    else:
        s = f"{n1}  {_n(x1)}  {_n(y1)}  {_n(z1)}  TO  {n2}  {_n(x2)}  {_n(y2)}  {_n(z2)}"
    if mode:
        s += f"  {mode}"
    for key, val in kw.items():
        if val is not None:
            s += f"  {key.upper()}  {val}"
    return s


def member_line(m: Member) -> str:
    s = f"{m.no}  {m.ja}  {m.jb}"
    if m.jc is not None:
        s += f"  JC  {m.jc}"
    if m.angle is not None:
        s += f"  ANGLE  {_n(m.angle)}"
    return s


def element_lines(elements: list[Element]) -> list[str]:
    """``QUAD`` and ``TRIANGLE`` blocks of ``ne n1 n2 n3 (n4)`` lines."""
    quads = [e for e in elements if len(e.nodes) == 4]
    tris = [e for e in elements if len(e.nodes) == 3]
    bad = [e.no for e in elements if len(e.nodes) not in (3, 4)]
    if bad:
        raise ValueError(f"elements {bad}: give 3 nodes (triangle) or 4 nodes (quad)")
    out: list[str] = []
    for header, group in (("QUAD", quads), ("TRIANGLE", tris)):
        if group:
            out.append(header)
            out += [f"{e.no}  " + "  ".join(str(n) for n in e.nodes) for e in group]
    return out


def member_range(m1: int, m2: int, ja: int, jb: int, jc: int | None = None) -> str:
    s = f"{m1}  TO  {m2}  {ja}  {jb}"
    if jc is not None:
        s += f"  JC  {jc}"
    return s


def restraint_line(codes: list[str], nodes: list[int]) -> str:
    return "  ".join(list(codes) + [str(n) for n in nodes])


def spring_line(direction: int, stiffness: float, nodes: list[int]) -> str:
    return f"S{direction}  {_n(stiffness)}  " + "  ".join(str(n) for n in nodes)


def release_line(ends: list[str], members: list[int]) -> str:
    return "  ".join(list(ends) + [str(m) for m in members])


def material_value_line(name: str, e: float, density: float | None = None,
                        pr: float | None = None, temp: float | None = None) -> str:
    s = f"VALUE  {name}  E  {_n(e)}"
    if density is not None:
        s += f"  D  {_n(density)}"
    if pr is not None:
        s += f"  PR  {_n(pr)}"
    if temp is not None:
        s += f"  TEMP  {_n(temp)}"
    return s


#: Model types seen in STRAP's own GEOIN log (``MODEL GRID`` under
#: ``/ JOINT COORDINATES``). Others are passed through but flagged as unverified.
VERIFIED_MODEL_TYPES = frozenset({"GRID"})


def model_type_line(model_type: str) -> str:
    word = model_type.strip().upper()
    if not word.isalpha():
        raise ValueError(f"model_type must be one word such as GRID, got {model_type!r}")
    return f"MODEL {word}"


def property_line(p: Property) -> str:
    if p.raw:
        return p.raw
    kind = p.kind.upper()
    if kind == "RECT":
        # Full keyword COMPUTE (verified live: the computed form is model-type
        # agnostic, unlike the direct AREA/INERT form which is plane-frame only).
        s = f"{p.no}  COMPUTE  RECT  H2  {_n(p.h2 or 0)}  H3  {_n(p.h3 or 0)}"
    elif kind == "PIPE":
        s = f"{p.no}  COMPUTE  PIPE  H2  {_n(p.h2 or 0)}  T1  {_n(p.t1 or 0)}"
    elif kind == "TAB":
        s = f"{p.no}  TAB  {p.table}  {p.section}"
        if p.axis:
            s += f"  {p.axis}"
    elif kind == "THICK":
        s = f"{p.no}  THICKNESS  {_n(p.thickness or 0)}"
    elif kind == "COMP":
        s = comp_section(p)
    elif kind == "A":
        # Direct area/inertia (space-frame form: A, I2, I3). Verified that the
        # abbreviations A/I and the plane-frame AREA/INERT are NOT accepted when
        # the model is space; prefer COMPUTE RECT/PIPE.
        s = f"{p.no}  A  {_n(p.a or 0)}  I2  {_n(p.i or 0)}  I3  {_n(p.i or 0)}"
    else:
        raise ValueError(f"unsupported property kind: {p.kind}")
    if p.mat is not None:
        s += f"  MAT  {p.mat}"
    if kind == "COMP" and p.rotate:
        s += "  ROTATE"
    return s


def comp_section(p: Property) -> str:
    """``n COMP shape dims (J) (SF|SF2 SF3)`` — MAT/ROTATE are appended by the
    caller (MAT) and here (ROTATE)."""
    shape = (p.shape or "").upper()
    if shape not in COMP_SHAPES:
        raise ValueError(f"COMP shape must be one of {sorted(COMP_SHAPES)}, got {p.shape!r}")
    allowed, required = COMP_SHAPES[shape]
    dims = {k.upper(): v for k, v in p.dims.items()}
    unknown = sorted(set(dims) - set(allowed))
    if unknown:
        raise ValueError(f"COMP {shape} does not take {unknown}; allowed {list(allowed)}")
    missing = [k for k in required if k not in dims]
    if missing:
        raise ValueError(f"COMP {shape} requires {missing}")
    if p.rotate and shape not in _ROTATABLE:
        raise ValueError(f"ROTATE applies only to {sorted(_ROTATABLE)} sections")
    s = f"{p.no}  COMP  {shape}"
    for key in allowed:
        if key in dims:
            s += f"  {key}  {_n(dims[key])}"
    for key, val in (("J", p.j), ("SF", p.sf), ("SF2", p.sf2), ("SF3", p.sf3)):
        if val is not None:
            s += f"  {key}  {_n(val)}"
    return s


def copy_line(c: Copy) -> str:
    if (c.to is None) == (c.to_node is None):
        raise ValueError("COPY needs exactly one of 'to' (coordinates) or 'to_node'")
    target = f"N  {c.to_node}" if c.to_node is not None else "  ".join(_n(v) for v in c.to)
    items = "  ".join(str(n) for n in c.nodes)
    return f"COPY  {c.ref_node}  TO  {target}  ELEM  {c.elem_inc}  NODE  {c.node_inc}  LIST  {items}"


def beta_line(angle: float, members: list[int | str]) -> str:
    """Rotate member local axes: ``BETA angle m1 m2 ...`` (under / MEMBER INCIDENCES)."""
    return f"BETA  {_n(angle)}  " + "  ".join(str(m) for m in members)


def property_group_line(prop: int, *member_specs: str) -> str:
    """Assign property ``prop`` to members; ``member_specs`` are strings like
    ``"1 TO 28"`` or ``"13 TO 16"``."""
    return f"{prop}  " + "  ".join(member_specs)


class GeometryFile:
    """An ordered list of command sections rendered to a batch geometry file."""

    def __init__(self, mode: str = "REPLACE") -> None:
        if mode not in ("REPLACE", "ADD"):
            raise ValueError("geometry file mode must be REPLACE or ADD")
        self.mode = mode
        self._sections: list[tuple[str, list[str]]] = []
        self._units: str | None = None

    def set_units(self, force: str = "KN", length: str = "M") -> GeometryFile:
        """Emit the batch ``/ UNITS force length`` header (header only, no body;
        appendix "Batch mode - geometry"). Placed first so all data use it."""
        self._units = f"/ UNITS {force.upper()} {length.upper()}"
        return self

    def section(self, header: str, lines: list[str] | str) -> GeometryFile:
        if isinstance(lines, str):
            lines = lines.splitlines()
        body = [ln for ln in lines if ln.strip()]
        if body:
            self._sections.append((header, body))
        return self

    add_raw = section  # alias for clarity

    # --- typed convenience ----------------------------------------------------
    def add_joints(self, joints: list[Joint], coord2d: bool = False,
                   model_type: str | None = None) -> GeometryFile:
        """Add joints under ``/ JOINT COORDINATES``. With ``coord2d=True`` a
        ``COORD 2`` line is emitted first so STRAP expects two coordinates per
        node instead of three. ``model_type`` (e.g. ``GRID``) adds the
        ``MODEL GRID`` line STRAP itself logs there; without it a REPLACE file is
        read as a space model."""
        lines = [joint_line(j, coord2d=coord2d) for j in joints]
        head = [COORD_2D] if coord2d else []
        if model_type:
            head.append(model_type_line(model_type))
        return self.section(JOINT_COORDINATES, head + lines)

    def add_members(self, members: list[Member],
                    elements: list[Element] | None = None) -> GeometryFile:
        """Beams, then elements under ``QUAD`` / ``TRIANGLE`` (with a leading
        ``BEAM`` header when elements follow, as STRAP writes it)."""
        lines = element_lines(elements or [])
        beams = [member_line(m) for m in members]
        if lines and beams:
            beams.insert(0, "BEAM")
        return self.section(MEMBER_INCIDENCES, beams + lines)

    def add_restraints(self, restraints: list[Restraint]) -> GeometryFile:
        return self.section(
            RESTRAINTS,
            [restraint_line(r.codes, r.nodes) for r in restraints],
        )

    def add_springs(self, springs: list[Spring]) -> GeometryFile:
        return self.section(
            SPRINGS,
            [spring_line(s.direction, s.stiffness, s.nodes) for s in springs],
        )

    def add_releases(self, releases: list[Release]) -> GeometryFile:
        return self.section(
            BEAM_END_RELEASES,
            [release_line(r.ends, r.members) for r in releases],
        )

    def add_materials(self, materials: list[Material]) -> GeometryFile:
        """Add materials under ``/ MATERIAL``. Named references are plain name
        lines; materials with ``e`` set become ``VALUE`` lines."""
        lines: list[str] = []
        for m in materials:
            if m.e is None:
                lines.append(m.name)
            else:
                lines.append(material_value_line(m.name, m.e, m.density, m.pr, m.temp))
        return self.section(MATERIAL, lines)

    def add_properties(self, properties: list[Property],
                       units: str | None = None) -> GeometryFile:
        """Define sections. ``units`` (e.g. ``"CM"``) emits a leading ``UNITS``
        line so dimensions are read in that length unit, as STRAP's own logs do."""
        lines = [property_line(p) for p in properties]
        if units and lines:
            lines.insert(0, f"UNITS  {units.upper()}")
        return self.section(PROPERTY_DEFINITION, lines)

    def add_copies(self, copies: list[Copy]) -> GeometryFile:
        return self.section(DUPLICATE_A_BLOCK, [copy_line(c) for c in copies])

    def add_member_rotations(self, rotations: list[tuple[float, list[int | str]]]) -> GeometryFile:
        """``rotations`` = [(beta_angle, [members...]), ...]."""
        return self.section(MEMBER_INCIDENCES, [beta_line(a, ms) for a, ms in rotations])

    def add_property_groups(self, lines: list[str]) -> GeometryFile:
        """Assign properties to members. ``lines`` are property-group commands."""
        return self.section(PROPERTY_NUMBER, lines)

    # --- rendering -----------------------------------------------------------
    def render(self) -> str:
        parts = [self.mode]
        if self._units:
            parts.append(self._units)
        for header, lines in self._sections:
            parts.append(header)
            parts.extend(lines)
        return "\n".join(parts) + "\n"

    def write(self, path) -> None:
        # Windows line endings (matches ATIR's own demo files).
        Path(path).write_text(self.render(), encoding="ascii", newline="\r\n")


def _n(v: float) -> str:
    return f"{v:g}"

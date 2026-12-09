"""STRAP steel section tables: the documented ASCII exchange format and USERSECT.DAT.

1. **Steel table ASCII file** (``stable.chm`` "ASCII file format"). STRAP's
   steel-table utility exports the user table (``PROPTABS.DAT``) to this format
   and retrieves sections from it ("Retrieve sections → ASCII file"), so a file
   written here can be imported into STRAP. Layout:

   * type header: column 1 ``#``, columns 2-9 type name, column 14 shape code;
   * per section, 6 rows: columns 2-17 title (first row), then six 10-column
     fields at 18-27 … 68-77 → 36 data items; every item MUST have a decimal point;
   * footer: ``END`` in columns 1-3.

   Item meanings come from the two tables in the help (hot-rolled + cold-formed
   types 21-26, and user cold-formed type 30) — see :data:`HOT_ROLLED_ITEMS`
   and :data:`COLD_FORMED_ITEMS`. Units: cm (or inch), weight = kg/m × 10.

2. **USERSECT.DAT** (``stable.chm`` "Cold formed section file"): user-defined
   cold-formed *shapes* as chains of segments. Layout as documented, plus two
   details only visible in the shipped file: every type block repeats its title
   before line 1, and factor lines are padded to 8 five-column fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

#: Shape codes (column 14 of a type header).
SHAPE_CODES: dict[int, str] = {
    1: "I", 2: "U", 3: "RHS", 4: "L", 5: "T", 6: "Pipe", 7: "2L", 8: "2[", 9: "I+[",
    21: "C (old)", 22: "C+lips (old)", 23: "hat (old)", 24: "Z (old)",
    25: "Z+lips (old)", 26: "L (old)", 30: "user cold-formed",
}

#: Items 1-36 for hot-rolled and old cold-formed types (help table, abbreviated;
#: several items change meaning by shape — see the full table in the help).
HOT_ROLLED_ITEMS: tuple[str, ...] = (
    "weight_kg_m_x10", "height", "width", "web_thickness",
    "flange_thickness_or_bend_radius", "web_depth_between_fillets_or_lip",
    "Ix", "Iy", "Zx_or_Iu_or_Sx", "Zy_or_Iv_or_Sy", "buckling_u_or_Sx_or_Iu",
    "torsional_index_x_or_Sy_or_Iv", "warping_H", "J", "area",
    "Zx_K2", "Zx_n", "Zx_K3", "Zx_K4", "Zy_K2_or_K2", "Zy_n_or_K3",
    "Zy_K3_or_K1", "Zy_K4_or_K2", "U_K3", "U_n", "U_K2", "U_K3b",
    "not_used_28", "Sy_or_Sx", "cg_ey", "distance_between_sections",
    "not_used_32", "fy_group", "not_used_34", "not_used_35", "not_used_36",
)

#: Items 1-36 for user cold-formed sections (type 30).
COLD_FORMED_ITEMS: tuple[str, ...] = (
    ("weight_kg_m_x10", "height", "width", "web_thickness", "bend_radius",
     "segments_signed", "Ix", "Iy", "Sx", "Sy", "x0_shear_centre", "y0_shear_centre",
     "warping_Cw", "J", "area")
    + tuple(f"segment_{i}_length" for i in range(1, 15))
    + ("usersect_line_x100", "distance_between_sections", "not_used_32", "fy_group",
       "connection_height_or_j_least", "j_most", "Iu_minor_principal")
)

assert len(HOT_ROLLED_ITEMS) == 36 and len(COLD_FORMED_ITEMS) == 36


def item_names(code: int) -> tuple[str, ...]:
    return COLD_FORMED_ITEMS if code == 30 else HOT_ROLLED_ITEMS


@dataclass
class SteelSection:
    title: str
    items: list[float]

    def named(self, code: int) -> dict[str, float]:
        return dict(zip(item_names(code), self.items))


@dataclass
class SteelType:
    name: str
    code: int
    sections: list[SteelSection] = field(default_factory=list)


def _field(v: float) -> str:
    """A 10-column numeric field that always contains a decimal point."""
    for decimals in (3, 2, 1, 0):
        text = f"{v:.{decimals}f}" + ("." if decimals == 0 else "")
        if len(text) <= 10:
            return text.rjust(10)
    raise ValueError(f"value {v!r} does not fit a 10-column field")


def render_ascii(types: list[SteelType]) -> str:
    lines: list[str] = []
    for t in types:
        if len(t.name) > 8:
            raise ValueError(f"type name {t.name!r} longer than 8 characters")
        if t.code not in SHAPE_CODES:
            raise ValueError(f"unknown shape code {t.code}")
        lines.append(f"#{t.name:<8}    {t.code}")
        for s in t.sections:
            if len(s.items) != 36:
                raise ValueError(f"section {s.title!r}: need 36 items, got {len(s.items)}")
            if len(s.title) > 16:
                raise ValueError(f"section title {s.title!r} longer than 16 characters")
            for row in range(6):
                lead = f" {s.title:<16}" if row == 0 else " " * 17
                lines.append(lead + "".join(_field(v) for v in s.items[row * 6:row * 6 + 6]))
    lines.append("END")
    return "\r\n".join(lines) + "\r\n"


def parse_ascii(text: str) -> list[SteelType]:
    types: list[SteelType] = []
    current: SteelType | None = None
    pending: SteelSection | None = None
    for raw in text.replace("\r\n", "\n").split("\n"):
        if not raw.strip():
            continue
        if raw.startswith("END"):
            break
        if raw.startswith("#"):
            current = SteelType(name=raw[1:9].strip(), code=int(raw[9:].split()[0]))
            types.append(current)
            continue
        if current is None:
            raise ValueError("data row before a '#' type header")
        values = [float(raw[c:c + 10]) for c in range(17, 77, 10) if raw[c:c + 10].strip()]
        title = raw[1:17].strip()
        if title:
            pending = SteelSection(title=title, items=[])
            current.sections.append(pending)
        if pending is None:
            raise ValueError("data row before a section title")
        pending.items.extend(values)
    for t in types:
        for s in t.sections:
            if len(s.items) != 36:
                raise ValueError(f"{t.name}/{s.title}: expected 36 items, got {len(s.items)}")
    return types


# --- USERSECT.DAT ---------------------------------------------------------------
MAX_SEGMENTS, MAX_PARAMS = 14, 7


def _fnum(v: float) -> str:
    """Fortran-style real as in the shipped file: 0. / -1. / 0.5"""
    text = f"{v:.10g}"
    return text if ("." in text or "e" in text) else text + "."


@dataclass
class ColdFormedShape:
    title: str
    nseg: int
    npar: int
    double: int = 0                 # IDB: 0 single, 1 double
    xdis: float = 0.0               # distance between doubles (-1 = prompt)
    first_horizontal: int = 0       # IFIR
    xht: float = 0.0                # connection height fraction (doubles)
    reserved: tuple[int, int] = (0, 0)   # columns 26-33, undocumented — preserved
    ityp: int = 0                   # serial number → PROPTABS.DAT item 30
    param_from_segments: list[list[float]] = field(default_factory=list)   # NPAR x NSEG
    prompts: list[str] = field(default_factory=list)                         # NPAR
    segments_from_params: list[list[float]] = field(default_factory=list)  # NSEG x NPAR

    def validate(self) -> None:
        if not 1 <= self.nseg <= MAX_SEGMENTS:
            raise ValueError(f"NSEG must be 1..{MAX_SEGMENTS}")
        if not 1 <= self.npar <= MAX_PARAMS:
            raise ValueError(f"NPAR must be 1..{MAX_PARAMS}")
        if len(self.param_from_segments) != self.npar or len(self.prompts) != self.npar:
            raise ValueError("need NPAR parameter rows and NPAR prompts")
        if len(self.segments_from_params) != self.nseg:
            raise ValueError("need NSEG segment rows")
        if any(len(r) > max(8, self.nseg) for r in self.param_from_segments):
            raise ValueError("parameter rows have one factor per segment")
        if any(len(r) > 8 for r in self.segments_from_params):
            raise ValueError("segment rows have one factor per parameter")

    def segment_lengths(self, params: list[float]) -> list[float]:
        """Signed segment lengths for given parameter values (+ right/up, − left/down)."""
        if len(params) != self.npar:
            raise ValueError(f"{self.title}: need {self.npar} parameters")
        return [sum(k * p for k, p in zip(row, params)) for row in self.segments_from_params]

    def info(self) -> dict:
        return {"title": self.title, "segments": self.nseg, "parameters": self.prompts,
                "double": bool(self.double), "first_segment": "horizontal"
                if self.first_horizontal else "vertical", "serial": self.ityp}

    def render(self) -> list[str]:
        self.validate()
        width = max(8, self.nseg)
        line1 = (f"{self.nseg:3d}{self.npar:3d}{self.double:2d}{_fnum(self.xdis):>10}"
                 f"{self.first_horizontal:2d}{_fnum(self.xht):>5}"
                 f"{self.reserved[0]:4d}{self.reserved[1]:4d}{self.ityp:4d}")
        pad = lambda row, n: "".join(f"{_fnum(k):>5}" for k in list(row) + [0.0] * (n - len(row)))
        return ([self.title, line1]
                + [pad(r, width) for r in self.param_from_segments]
                + list(self.prompts)
                + [pad(r, 8) for r in self.segments_from_params]
                + ["END"])


def _int(text: str) -> int:
    return int(text) if text.strip() else 0


def _float(text: str) -> float:
    return float(text) if text.strip() else 0.0


def _factors(line: str) -> list[float]:
    return [float(line[c:c + 5]) for c in range(0, len(line.rstrip()), 5) if line[c:c + 5].strip()]


@dataclass
class UserSectFile:
    titles: list[str]
    shapes: list[ColdFormedShape]
    raw_blocks: list[list[str]]       # original text of each block (lossless output)
    newline: str = "\r\n"
    trailer: list[str] = field(default_factory=list)   # blank lines after the last block

    def render(self) -> str:
        lines = list(self.titles) + ["END"]
        for block in self.raw_blocks:
            lines.extend(block)
        lines.extend(self.trailer)
        return self.newline.join(lines) + self.newline

    def add(self, shape: ColdFormedShape) -> int:
        """Append a new shape; returns its 1-based line number in the title list
        (PROPTABS item 30 = 100 × this number)."""
        if any(s.title.strip().lower() == shape.title.strip().lower() for s in self.shapes):
            raise ValueError(f"shape {shape.title!r} already exists")
        block = shape.render()
        self.titles.append(shape.title)
        self.shapes.append(shape)
        self.raw_blocks.append(block)
        return len(self.titles)


def parse_usersect(text: str) -> UserSectFile:
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    if lines and lines[-1] == "":
        lines.pop()
    end = next(i for i, ln in enumerate(lines) if ln.strip() == "END")
    titles = lines[:end]
    shapes, raw_blocks = [], []
    i = end + 1
    while i < len(lines):
        start = i                      # blank lines before a block stay with it
        while i < len(lines) and not lines[i].strip():
            i += 1
        if i == len(lines):
            return UserSectFile(titles=titles, shapes=shapes, raw_blocks=raw_blocks,
                                newline=newline, trailer=lines[start:])
        title = lines[i]
        h = lines[i + 1]
        nseg, npar = int(h[0:3]), int(h[3:6])
        shape = ColdFormedShape(
            title=title, nseg=nseg, npar=npar, double=_int(h[6:8]),
            xdis=_float(h[8:18]), first_horizontal=_int(h[18:20]), xht=_float(h[20:25]),
            reserved=(_int(h[25:29]), _int(h[29:33])), ityp=_int(h[33:37]))
        i += 2
        shape.param_from_segments = [_factors(lines[i + k]) for k in range(npar)]
        i += npar
        shape.prompts = [lines[i + k].strip() for k in range(npar)]
        i += npar
        shape.segments_from_params = [_factors(lines[i + k])[:npar] for k in range(nseg)]
        i += nseg
        if lines[i].strip() != "END":
            raise ValueError(f"USERSECT block {title.strip()!r}: expected END at line {i + 1}")
        i += 1
        shapes.append(shape)
        raw_blocks.append(lines[start:i])
    return UserSectFile(titles=titles, shapes=shapes, raw_blocks=raw_blocks, newline=newline)


def read_usersect(path: Path) -> UserSectFile:
    return parse_usersect(path.read_bytes().decode("latin-1"))

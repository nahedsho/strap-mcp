"""Reader for STRAP geometry command files (``GEOINnnn.DAT`` and batch GEOM files).

``GEOINnnn.DAT`` is STRAP's plain-text log of every geometry command; STRAP
replays it into the binary ``GEOMnnn.DAT`` when recovering a model
(``strap.chm`` "Recover model geometry"), so it is the readable source of truth
for a model's geometry. The same grammar is what our builder emits, so this
parser also round-trips :class:`~strap_mcp.geometry.GeometryFile` output.

Layout: a first line ``IGNORE`` / ``REPLACE`` / ``ADD``, then ``/ HEADER`` lines
each followed by command lines. ``;`` starts a comment line (``; NEW SESSION``,
``; END OF COMMAND``). Header spellings vary in STRAP's own logs
(``/ RESTRAINS``, ``/ PROPERTY NUMBERS``), so each header is also mapped to a
canonical name.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

MODES = ("IGNORE", "REPLACE", "ADD")

#: Spelling variants seen in STRAP's logs / manuals -> canonical header.
_CANONICAL: dict[str, str] = {
    "RESTRAINS": "RESTRAINTS",
    "PROPERTY NUMBERS": "PROPERTY NUMBER",
    "PROPERTIES GROUPS": "PROPERTY NUMBER",
    "PROPERTY TABLE": "PROPERTIES TABLE",
    "PROPERTY DEFINITION": "PROPERTIES TABLE",
    "BEAM END RELEASES": "MEMBER RELEASES",
    "MATERIALS": "MATERIAL",
    "DUPLICATE": "DUPLICATE A BLOCK",
    "COPY": "DUPLICATE A BLOCK",
}


#: Header lines that are complete commands without a body ("/ Units M Ton").
#: They must survive a replay: dropping UNITS silently rescales the model.
_HEADER_COMMANDS = ("UNITS", "COORD")


def is_header_command(canonical: str) -> bool:
    return canonical.split(" ")[0].startswith(_HEADER_COMMANDS)


def _is_model_line(line: str) -> bool:
    words = line.upper().split()
    return len(words) == 2 and words[0] == "MODEL"


def canonical_header(header: str) -> str:
    name = " ".join(header.lstrip("/").split()).upper()
    if name.split(" ")[0] == "UNITS":
        return "UNITS"
    return _CANONICAL.get(name, name)


@dataclass
class Section:
    header: str                 # as written, normalised spacing (e.g. "/ RESTRAINS")
    canonical: str              # canonical name (e.g. "RESTRAINTS")
    lines: list[str] = field(default_factory=list)


@dataclass
class GeoinFile:
    mode: str
    sections: list[Section] = field(default_factory=list)
    comments: int = 0

    def nonempty(self) -> list[Section]:
        """Sections with lines, plus body-less header commands such as UNITS."""
        return [s for s in self.sections if s.lines or is_header_command(s.canonical)]

    @property
    def units(self) -> str | None:
        """Last ``/ UNITS force length`` header (as written), or None."""
        found = None
        for s in self.sections:
            if s.canonical == "UNITS":
                found = s.header.lstrip("/").strip()
        return found

    def header_counts(self) -> dict[str, int]:
        return dict(Counter(s.canonical for s in self.nonempty()))

    def lines_for(self, canonical: str) -> list[str]:
        out: list[str] = []
        for s in self.sections:
            if s.canonical == canonical:
                out.extend(s.lines)
        return out

    @property
    def model_type(self) -> str | None:
        """Last ``MODEL GRID``-style line under ``/ JOINT COORDINATES`` (STRAP logs a
        model-type change there). None = never changed; a REPLACE file without it
        is read as a space model."""
        found = None
        for ln in self.lines_for("JOINT COORDINATES"):
            words = ln.upper().split()
            if len(words) == 2 and words[0] == "MODEL":
                found = words[1]
        return found

    def summary(self) -> dict:
        joints = self.lines_for("JOINT COORDINATES")
        return {
            "mode": self.mode,
            "model_type": self.model_type,
            "units": self.units,
            "sections": len(self.nonempty()),
            "empty_headers": len(self.sections) - len(self.nonempty()),
            "comment_lines": self.comments,
            "headers": self.header_counts(),
            "joint_lines": sum(1 for ln in joints if not ln.upper().startswith("COORD")),
            "generated_joint_lines": sum(1 for ln in joints if " TO " in f" {ln.upper()} "),
            "member_lines": len(self.lines_for("MEMBER INCIDENCES")),
        }

    def replay(self) -> str:
        """A REPLACE batch geometry file that rebuilds the model. The model type
        goes into the first ``/ JOINT COORDINATES`` section, right after its
        ``COORD`` line (laptop: accepted there; before any header it is an
        ILLEGAL HEADER). Sections left with only a ``COORD`` line are dropped."""
        model = self.model_type
        parts = ["REPLACE"]
        placed = False
        for s in self.nonempty():
            lines = [ln for ln in s.lines if not _is_model_line(ln)]
            if s.canonical == "JOINT COORDINATES":
                if all(ln.upper().startswith("COORD") for ln in lines):
                    if not placed and model:
                        parts += [s.header, *lines, f"MODEL {model}"]
                        placed = True
                    continue
                if not placed and model:
                    at = 1 if lines[0].upper().startswith("COORD") else 0
                    lines = lines[:at] + [f"MODEL {model}"] + lines[at:]
                    placed = True
            elif not lines and not is_header_command(s.canonical):
                continue
            parts.append(s.header)
            parts.extend(lines)
        return "\n".join(parts) + "\n"

    def render(self, mode: str | None = None) -> str:
        """Normalised text: no comments, no empty sections, CRLF-agnostic.
        ``mode="REPLACE"`` gives a batch geometry file that rebuilds the model
        (a GEOIN log starts with IGNORE, which batch files must not use)."""
        parts = [mode or self.mode]
        for s in self.nonempty():
            parts.append(s.header)
            parts.extend(s.lines)
        return "\n".join(parts) + "\n"


def parse_geoin(text: str) -> GeoinFile:
    mode = "REPLACE"
    sections: list[Section] = []
    comments = 0
    seen_mode = False
    current: Section | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            comments += 1
            continue
        if not seen_mode:
            seen_mode = True
            if line.upper() in MODES:
                mode = line.upper()
                continue
        if line.startswith("/"):
            canonical = canonical_header(line)
            words = " ".join(line.lstrip("/").split())
            # keep the original spelling of header commands ("/ Units M Ton")
            header = "/ " + (words if is_header_command(canonical) else words.upper())
            current = Section(header=header, canonical=canonical)
            sections.append(current)
            continue
        if current is None:
            # Command before any header: keep it under an anonymous section.
            current = Section(header="/", canonical="")
            sections.append(current)
        current.lines.append(" ".join(line.split()))
    return GeoinFile(mode=mode, sections=sections, comments=comments)


def read_geoin(path: Path) -> GeoinFile:
    return parse_geoin(path.read_text(encoding="latin-1", errors="replace"))


_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_SINGLE = re.compile(rf"^(\d+)((?:\s+{_NUM}){{2,3}})$")
_RANGE = re.compile(rf"^(\d+)((?:\s+{_NUM}){{2,3}})\s+TO\s+(\d+)((?:\s+{_NUM}){{2,3}})\s+EQ$",
                    re.IGNORECASE)


def expand_joints(geo: GeoinFile) -> tuple[dict[int, tuple[float, float, float]], list[str]]:
    """Final node coordinates from the joint commands of a GEOIN log.

    Handles ``COORD 2/3``, single nodes ``n x y (z)`` and equally spaced lines
    ``n1 x y (z) TO n2 x y (z) EQ`` (node increment 1); a later definition of the
    same node replaces the earlier one. Other forms (grids, cylindrical, copies,
    deletions) are returned as unhandled lines, never guessed.
    """
    nodes: dict[int, tuple[float, float, float]] = {}
    unhandled: list[str] = []
    for line in geo.lines_for("JOINT COORDINATES"):
        text = line.strip()
        up = text.upper()
        if up.startswith("COORD") or _is_model_line(text):     # not node commands
            continue
        m = _SINGLE.match(text)
        if m:
            v = [float(x) for x in m.group(2).split()]
            nodes[int(m.group(1))] = (v[0], v[1], v[2] if len(v) == 3 else 0.0)
            continue
        m = _RANGE.match(text)
        if m:
            n1, n2 = int(m.group(1)), int(m.group(3))
            a = [float(x) for x in m.group(2).split()]
            b = [float(x) for x in m.group(4).split()]
            if len(a) != len(b) or n2 <= n1:
                unhandled.append(text)
                continue
            a += [0.0] * (3 - len(a))
            b += [0.0] * (3 - len(b))
            steps = n2 - n1
            for k in range(steps + 1):
                nodes[n1 + k] = tuple(a[i] + (b[i] - a[i]) * k / steps for i in range(3))
            continue
        unhandled.append(text)
    return nodes, unhandled

"""Lossless reader/editor for ATIR's INI files (strap.ini, beamd.ini, colw.ini, ...).

How ATIR uses these files (``strap.chm`` "STRAP.INI / Registry"): the INI in the
program folder holds the **installation defaults**. When a user changes a value in
a program's Setup dialog, it is stored per user and takes priority over the INI.
A few options exist *only* in the INI (see :data:`DOCUMENTED`). This MCP never
reads per-user settings stored outside these files, so every result carries
:data:`PRECEDENCE_NOTE`.

Conventions observed in the shipped files:

* a ``xx`` prefix disables a key or a whole section (``xx[MISC]``, ``xxProtection``);
* sections can repeat (``[BS8007]`` appears twice in strap.ini). Windows' INI
  API normally reads the first occurrence, so reads and edits use the first one
  and duplicates are reported;
* lines that are not ``key=value`` are kept untouched.

Editing is surgical: only the target line changes, everything else (comments,
order, spacing, duplicates, line endings) is preserved byte-for-byte.

Protection/licence entries are never returned or written, even when disabled.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

#: Program name -> INI file name in the install folder.
PROGRAM_FILES: dict[str, str] = {
    "strap": "strap.ini",
    "beamd": "beamd.ini",
    "colw": "colw.ini",
    "found": "found.ini",
    "barsw": "barsw.ini",
    "cros": "cross.ini",
}

PRECEDENCE_NOTE = (
    "INI values are installation defaults. If this option was changed in the "
    "program's Setup dialog, that per-user value takes priority (strap.chm "
    "'STRAP.INI / Registry'); this MCP does not read per-user settings."
)

#: Section/key names that are never exposed or written.
_SENSITIVE = re.compile(r"protect|licen[cs]|serial|hasp|dongle|passw|activat", re.IGNORECASE)

#: Sections whose values are commands STRAP will execute; writing needs confirmation.
COMMAND_SECTIONS = frozenset({"UTILITIES"})

#: Options documented in the help (program -> section -> key -> description).
DOCUMENTED: dict[str, dict[str, dict[str, str]]] = {
    "strap": {
        "MISC": {
            "SectionUnit": "INI-only. Default unit for section dimensions: mm, cm, meter, inch, feet",
            "GeoLineType": "INI-only. Graphic results geometry line type: SOLID or DASHED",
            "DispLineType": "INI-only. Graphic results deflection line type: SOLID or DASHED",
            "DiagramLineType": "INI-only. Graphic results diagram line type: SOLID or DASHED",
            "Delimiter": "INI-only. Delimited-file separator as an ASCII code (',' = 44, ';' = 59, TAB = 9)",
            "DelimiterTitle": "INI-only. Print table headers in delimited output: TRUE or FALSE",
        },
        "STBATCH": {
            "VARn": "Initial value of STBatch report variable n (#VAR_Rn / #VAR_In); no equations",
        },
        "UTILITIES": {
            "NumMenus": "Number of entries added to STRAP's Utilities menu",
            "Namen": "Menu text of entry n",
            "Commandn": "Command run by entry n (default folder: STRAP program folder)",
        },
    },
}

_SECTION = re.compile(r"^\s*(xx)?\[([^\]]+)\]\s*$", re.IGNORECASE)
_KEYVAL = re.compile(r"^(\s*)([^=;\[\s][^=]*?)(\s*=\s*)(.*?)(\s*)$")


class SensitiveEntryError(PermissionError):
    """Raised when asked to read or write a protection/licence entry."""


def is_sensitive(name: str) -> bool:
    return bool(_SENSITIVE.search(name))


@dataclass
class _Line:
    text: str
    section: str | None = None      # section this line belongs to (as written)
    section_index: int = -1         # which occurrence of that section
    key: str | None = None
    disabled: bool = False          # xx-prefixed key or inside a disabled section


@dataclass
class IniFile:
    lines: list[_Line] = field(default_factory=list)
    newline: str = "\r\n"
    trailing_newline: bool = True

    # --- parsing -------------------------------------------------------------
    @classmethod
    def parse(cls, text: str) -> IniFile:
        newline = "\r\n" if "\r\n" in text else "\n"
        trailing = text.endswith(newline)
        out = cls(newline=newline, trailing_newline=trailing)
        section: str | None = None
        sec_disabled = False
        seen: dict[str, int] = {}
        index = -1
        # Split on the file's own line ending only: str.splitlines() would also
        # break on bytes such as 0x85, which occur in non-English titles.
        body = text[:-len(newline)] if trailing else text
        for raw in (body.split(newline) if body else []):
            m = _SECTION.match(raw)
            if m:
                sec_disabled = bool(m.group(1))
                section = m.group(2).strip()
                if not sec_disabled:
                    index = seen.get(section.upper(), -1) + 1
                    seen[section.upper()] = index
                out.lines.append(_Line(raw, section, index, None, sec_disabled))
                continue
            km = _KEYVAL.match(raw)
            if km and not raw.lstrip().startswith(";"):
                key = km.group(2)
                disabled = sec_disabled or key.lower().startswith("xx")
                out.lines.append(_Line(raw, section, index, key, disabled))
            else:
                out.lines.append(_Line(raw, section, index, None, sec_disabled))
        return out

    def render(self) -> str:
        body = self.newline.join(ln.text for ln in self.lines)
        return body + (self.newline if self.trailing_newline else "")

    # --- queries ---------------------------------------------------------------
    def _active_keys(self):
        for i, ln in enumerate(self.lines):
            if ln.key is None or ln.disabled or ln.section is None:
                continue
            if is_sensitive(ln.section) or is_sensitive(ln.key):
                continue
            yield i, ln

    def sections(self) -> list[dict]:
        """Summary of active sections (first occurrence semantics)."""
        info: dict[str, dict] = {}
        for ln in self.lines:
            if ln.section is None or ln.disabled or is_sensitive(ln.section):
                continue
            entry = info.setdefault(ln.section.upper(), {"name": ln.section, "keys": 0,
                                                         "occurrences": 0})
            if ln.key is None and _SECTION.match(ln.text):
                entry["occurrences"] += 1
        for _, ln in self._active_keys():
            if ln.section_index == 0:
                info[ln.section.upper()]["keys"] += 1
        return list(info.values())

    def section(self, name: str) -> dict[str, str]:
        if is_sensitive(name):
            raise SensitiveEntryError(f"section {name!r} is off-limits")
        values: dict[str, str] = {}
        for _, ln in self._active_keys():
            if ln.section.upper() == name.upper() and ln.section_index == 0:
                values.setdefault(ln.key, _KEYVAL.match(ln.text).group(4))
        return values

    def get(self, section: str, key: str) -> str | None:
        if is_sensitive(key):
            raise SensitiveEntryError(f"key {key!r} is off-limits")
        for k, v in self.section(section).items():
            if k.upper() == key.upper():
                return v
        return None

    def duplicate_sections(self) -> list[str]:
        return [s["name"] for s in self.sections() if s["occurrences"] > 1]

    def disabled_count(self) -> int:
        return sum(1 for ln in self.lines if ln.key and ln.disabled
                   and not (is_sensitive(ln.key) or is_sensitive(ln.section or "")))

    # --- editing ---------------------------------------------------------------
    def set(self, section: str, key: str, value: str) -> tuple[str | None, str]:
        """Set ``key`` in the first active ``[section]``; returns (old, new line).

        Existing key: only its value changes (spacing kept). Missing key: inserted
        after the section's last key line. Missing section: appended at the end.
        """
        if is_sensitive(section) or is_sensitive(key):
            raise SensitiveEntryError("protection/licence entries cannot be written")
        if "\n" in value or "\r" in value:
            raise ValueError("value must be a single line")
        sec_up, key_up = section.upper(), key.upper()
        header_at = None
        last_in_section = None
        for i, ln in enumerate(self.lines):
            if ln.section is None or ln.disabled or ln.section.upper() != sec_up:
                continue
            if ln.section_index != 0:
                continue
            if header_at is None and _SECTION.match(ln.text):
                header_at = i
            if ln.key is not None:
                last_in_section = i
                if ln.key.upper() == key_up:
                    m = _KEYVAL.match(ln.text)
                    old = m.group(4)
                    ln.text = f"{m.group(1)}{m.group(2)}{m.group(3)}{value}{m.group(5)}"
                    return old, ln.text
        new_line = f"{key}={value}"
        if header_at is None:
            if self.lines and self.lines[-1].text.strip():
                self.lines.append(_Line(""))
            self.lines.append(_Line(f"[{section}]", section, 0))
            self.lines.append(_Line(new_line, section, 0, key))
        else:
            at = (last_in_section if last_in_section is not None else header_at) + 1
            self.lines.insert(at, _Line(new_line, self.lines[header_at].section, 0, key))
        return None, new_line


def read_ini(path: Path) -> IniFile:
    return IniFile.parse(path.read_bytes().decode("latin-1"))


def write_ini(path: Path, ini: IniFile) -> Path:
    """Write ``ini`` to ``path``; the first edit keeps a one-time backup
    ``<name>.mcp-orig`` of the untouched file. Returns the backup path."""
    backup = path.with_name(path.name + ".mcp-orig")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
    path.write_bytes(ini.render().encode("latin-1"))
    return backup


def delimiter_from_ascii(code: str | None, default: str = ",") -> str:
    """strap.ini ``Delimiter`` is an ASCII code (44 -> ','); fall back to ``default``."""
    try:
        return chr(int(str(code).strip()))
    except (TypeError, ValueError):
        return default

"""Licence/protection files are off-limits to every file tool.

The MCP never reads the Windows registry, never opens licence or protection
files and never calls ATIR's licence components. :data:`PROTECTED_PATTERNS`
lists those files; file tools call :func:`guard_path` before reading or writing.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

#: Licence / protection files and components. Matched case-insensitively against
#: the file *name*; these are never opened, listed in output, or modified.
PROTECTED_PATTERNS: tuple[str, ...] = (
    "*.lic",
    "*.hdn",
    "lockupd.atr",
    "datt.dat",
    "atrlcc*",
    "atirlicence*",
    "atrcmn*",
)


class ProtectedFileError(PermissionError):
    """Raised when a tool is asked to touch a licence-related file."""


def is_protected(path: Path | str) -> bool:
    """True if any component of ``path`` matches a protected pattern."""
    for part in Path(path).parts:
        name = part.lower()
        if any(fnmatch.fnmatch(name, pat) for pat in PROTECTED_PATTERNS):
            return True
    return False


def guard_path(path: Path | str) -> Path:
    """Return ``path`` as a Path, or raise if it is a licence-related file."""
    p = Path(path)
    if is_protected(p):
        raise ProtectedFileError(
            f"refusing to access {p.name!r}: licence-related files are off-limits"
        )
    return p

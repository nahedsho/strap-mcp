"""Licence *attestation* — the user declares it; the MCP never checks it.

Running an ATIR program (STBatch today; other modules later) requires a licensed
or trial installation. This server does **not** verify that in any way:

* it never reads the Windows registry,
* it never opens licence / protection files,
* it never inspects ATIR's licence DLL or calls it.

Instead the user *declares* the licence mode, either persistently with the
``STRAP_MCP_LICENCE`` environment variable (``licensed`` or ``trial``) or for the
current session through the ``atir_confirm_licence`` tool, which an agent calls
after **asking the user**. Tools that only generate or read files work without a
declaration; tools that launch an ATIR executable refuse until one is made.

:data:`PROTECTED_PATTERNS` lists licence-related files that no tool may open. File
tools call :func:`guard_path` before reading or writing anything.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

#: Accepted declarations.
MODES: tuple[str, ...] = ("licensed", "trial")

#: Environment variable holding a persistent declaration.
ENV_VAR = "STRAP_MCP_LICENCE"

# Session-level declaration set through the ``atir_confirm_licence`` tool.
_session_mode: str | None = None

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


def normalise(mode: str | None) -> str | None:
    if mode is None:
        return None
    value = mode.strip().lower()
    if value in ("licence", "license", "licenced"):
        value = "licensed"
    return value if value in MODES else None


def declare(mode: str) -> str:
    """Record the user's declaration for this session. Returns the stored mode."""
    global _session_mode
    value = normalise(mode)
    if value is None:
        raise ValueError(f"licence mode must be one of {MODES}, got {mode!r}")
    _session_mode = value
    return value


def clear() -> None:
    """Forget the session declaration (used by tests)."""
    global _session_mode
    _session_mode = None


def declared_mode(env_value: str | None) -> str | None:
    """The effective declaration: the session one wins over the environment."""
    return _session_mode or normalise(env_value)


def require(env_value: str | None) -> dict | None:
    """Return ``None`` if a declaration exists, else an error payload for a tool.

    The payload tells the agent to ask the user — it never suggests checking.
    """
    if declared_mode(env_value):
        return None
    return {
        "ok": False,
        "licence_declaration_required": True,
        "error": (
            "Running ATIR programs needs a licensed or trial installation. This MCP "
            "does not check licences. Ask the user whether they have a licence or a "
            "trial, then call atir_confirm_licence(mode='licensed'|'trial') "
            f"(or set {ENV_VAR}). File generation and dry_run work without it."
        ),
    }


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

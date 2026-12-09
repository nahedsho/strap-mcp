"""Configuration and discovery for the STRAP / BeamD installation.

STRAP is not installed in a fixed location and does not register a stable PATH
entry by default. STBatch.exe lives in the STRAP install folder; models live in
a *working folder* chosen per run (the ``MODEL ... (DIR folder)`` run-file
command, not the install folder). This module resolves those paths from a small
set of well-known sources, with sane fallbacks, and exposes the safety flags
that every tool honours (``read_only`` / ``dry_run``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import licence as _licence

# Well-known candidate install locations (checked in order).
_CANDIDATE_DIRS: tuple[str, ...] = (
    r"C:\Program Files\ATIR",
    r"C:\Program Files (x86)\ATIR",
    r"C:\ATIR",
    r"C:\STRAP",
    r"C:\STRAP1",        # default location used in the manual
    r"C:\STRAP_15",      # used in ATIR's install guide
    r"C:\BEAMD",
)

_STBATCH_NAMES: tuple[str, ...] = ("STBatch.exe", "stbatch.exe")


@dataclass
class Config:
    """Resolved runtime configuration for the MCP server."""

    # --- locations ---------------------------------------------------------
    strap_dir: Path | None = None          # STRAP install folder (contains STBatch.exe)
    stbatch_exe: Path | None = None        # resolved STBatch executable
    beamd_dir: Path | None = None          # BeamD install folder (detection only)
    model_dir: Path = field(default_factory=Path.cwd)  # default working folder for models

    # --- safety flags ------------------------------------------------------
    read_only: bool = False                # refuse any MODEL NEW / SOLVE / write
    dry_run: bool = False                  # generate files but never execute STBatch
    timeout_s: int = 3600                  # max wall-clock for a STBatch invocation
    idle_s: int = 180                      # no file progress this long -> 'stalled'
    end_processes: bool = True             # end this run's STRAP processes when stuck/done
    launch_from: str = "model"             # STBatch working folder: model | install
    capture: bool = True                   # screenshot/text of STRAP windows before ending

    # --- licence declaration (self-declared by the user, never verified) ----
    licence: str | None = None             # STRAP_MCP_LICENCE: "licensed" | "trial"

    # --- output shaping ----------------------------------------------------
    delimiter: str = ","                   # delimiter used in delimited report output

    @classmethod
    def from_env(cls, **overrides: object) -> Config:
        """Build a Config from environment variables, overridden by ``overrides``."""
        env = os.environ
        strap_dir = _first_path(
            env.get("STRAP_HOME"),
            env.get("STRAP_PATH"),
            env.get("STRAPFOLDER"),
        )
        model_dir = _first_path(env.get("STRAP_MODEL_DIR")) or Path.cwd()

        cfg = cls(
            strap_dir=strap_dir,
            model_dir=model_dir,
            read_only=_flag(env.get("STRAP_MCP_READ_ONLY")),
            dry_run=_flag(env.get("STRAP_MCP_DRY_RUN")),
            timeout_s=_int_or(env.get("STRAP_MCP_TIMEOUT_S"), 3600),
            idle_s=_int_or(env.get("STRAP_MCP_IDLE_S"), 180),
            end_processes=env.get("STRAP_MCP_END_PROCESSES", "1").strip().lower()
            not in {"0", "false", "no", "off"},
            launch_from=(env.get("STRAP_MCP_LAUNCH_FROM") or "model").strip().lower(),
            capture=env.get("STRAP_MCP_CAPTURE", "1").strip().lower()
            not in {"0", "false", "no", "off"},
            delimiter=env.get("STRAP_MCP_DELIMITER", ","),
            licence=env.get("STRAP_MCP_LICENCE"),
        )

        # Apply explicit overrides last so callers win.
        for key, value in overrides.items():
            if value is not None and hasattr(cfg, key):
                setattr(cfg, key, value)

        cfg._discover()
        return cfg

    def _discover(self) -> None:
        """Resolve install folders and the STBatch executable if not already set."""
        if not self.strap_dir:
            self.strap_dir = discover_strap_dir()
        if self.strap_dir and not self.stbatch_exe:
            self.stbatch_exe = find_stbatch(self.strap_dir)
        if not self.beamd_dir:
            self.beamd_dir = discover_beamd_dir()

    def runner_options(self) -> dict[str, object]:
        """Keyword arguments for the STBatch runner."""
        launch_dir = None
        if self.launch_from == "install" and self.stbatch_exe:
            launch_dir = self.stbatch_exe.parent
        return {"idle_s": self.idle_s, "end_processes": self.end_processes,
                "launch_dir": launch_dir, "capture": self.capture}

    @property
    def stbatch_available(self) -> bool:
        return bool(self.stbatch_exe and self.stbatch_exe.exists())

    def status(self) -> dict[str, object]:
        """A JSON-serialisable health summary for the ``strap_health`` tool."""
        return {
            "strap_dir": str(self.strap_dir) if self.strap_dir else None,
            "stbatch_exe": str(self.stbatch_exe) if self.stbatch_exe else None,
            "stbatch_available": self.stbatch_available,
            "beamd_dir": str(self.beamd_dir) if self.beamd_dir else None,
            "model_dir": str(self.model_dir),
            "read_only": self.read_only,
            "dry_run": self.dry_run,
            "timeout_s": self.timeout_s,
            "idle_s": self.idle_s,
            "end_processes": self.end_processes,
            "launch_from": self.launch_from,
            "capture": self.capture,
            "delimiter": self.delimiter,
            "licence_declared": _licence.declared_mode(self.licence),
            "licence_note": "self-declared by the user; this MCP never checks licences",
        }


def discover_strap_dir() -> Path | None:
    """Return the STRAP install folder, or None if it cannot be found."""
    for cand in _CANDIDATE_DIRS:
        p = Path(cand)
        if p.is_dir():
            return p
    return None


def discover_beamd_dir() -> Path | None:
    """Return the BeamD install folder, or None if it cannot be found."""
    for cand in _CANDIDATE_DIRS:
        p = Path(cand) / "BeamD"
        if p.is_dir():
            return p
    p = Path(r"C:\BEAMD")
    return p if p.is_dir() else None


def find_stbatch(strap_dir: Path) -> Path | None:
    """Locate STBatch.exe inside a STRAP install folder (case-insensitive)."""
    for name in _STBATCH_NAMES:
        cand = strap_dir / name
        if cand.is_file():
            return cand
    # Fall back to a shallow recursive scan.
    try:
        for child in strap_dir.rglob("*"):
            if child.is_file() and child.name.lower() == "stbatch.exe":
                return child
    except OSError:
        return None
    return None


def _first_path(*values: str | None) -> Path | None:
    for v in values:
        if v and v.strip():
            return Path(v.strip())
    return None


def _flag(value: str | None) -> bool:
    return value is not None and value.strip().lower() in {"1", "true", "yes", "on"}


def _int_or(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default

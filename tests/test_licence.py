"""Licence/protection files are off-limits; the registry is never touched."""

import re
from pathlib import Path

import pytest

from strap_mcp import licence

SRC = Path(__file__).resolve().parent.parent / "src" / "strap_mcp"


@pytest.mark.parametrize("name", [
    "HF00000.HDN", "LOCKUPD.ATR", "DATT.DAT", "atrlcc.dll", "ATRLCC64.DLL",
    "AtirLicence.exe", "key.lic", r"C:\STRAP\licence\HF00001.HDN",
])
def test_protected_files_are_refused(name):
    assert licence.is_protected(name)
    with pytest.raises(licence.ProtectedFileError):
        licence.guard_path(name)


@pytest.mark.parametrize("name", ["plan.dxf", "colw.ini", "GEOIN001.DAT", "crosec.atr"])
def test_normal_files_are_allowed(name):
    assert not licence.is_protected(name)


def test_source_never_touches_registry():
    """Project rule: the MCP must never read the Windows registry."""
    banned = re.compile(r"\bwinreg\b|\b_winreg\b|HKEY_|reg(\.exe)?\s+query", re.IGNORECASE)
    offenders = [p.name for p in SRC.rglob("*.py") if banned.search(p.read_text(encoding="utf-8"))]
    assert offenders == []

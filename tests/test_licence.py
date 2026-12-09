"""Tests for licence *attestation*: declared by the user, never checked."""

import re
from pathlib import Path

import pytest

from strap_mcp import licence

SRC = Path(__file__).resolve().parent.parent / "src" / "strap_mcp"


@pytest.fixture(autouse=True)
def _clean_session():
    licence.clear()
    yield
    licence.clear()


def test_no_declaration_blocks_execution():
    payload = licence.require(None)
    assert payload["ok"] is False
    assert payload["licence_declaration_required"] is True
    assert "Ask the user" in payload["error"]


@pytest.mark.parametrize("value", ["licensed", "trial", "LICENSE", " Trial "])
def test_env_declaration_allows_execution(value):
    assert licence.require(value) is None


def test_session_declaration_allows_execution():
    assert licence.declare("trial") == "trial"
    assert licence.require(None) is None


def test_invalid_declaration_rejected():
    with pytest.raises(ValueError):
        licence.declare("cracked")
    assert licence.require("maybe") is not None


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

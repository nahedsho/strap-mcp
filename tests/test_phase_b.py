"""Phase B: lossless ATIR INI reader/editor and the INI tools.

Synthetic INI text only; the optional corpus test round-trips the INI files of a
local install (``STRAP_DEMO_DIR``'s parent folder) without modifying them.
"""

import os
import shutil
from pathlib import Path

import pytest

from strap_mcp import licence
from strap_mcp.atirini import (
    IniFile,
    SensitiveEntryError,
    delimiter_from_ascii,
    read_ini,
    write_ini,
)

TMP = Path(__file__).parent / "_tmp_phase_b"

SAMPLE = (
    "\r\n"
    "[GENERAL]\r\n"
    "Use_Registry=YES\r\n"
    "\r\n"
    "xx[MISC]\r\n"
    "xxProtection=Z\r\n"
    "xx12345\r\n"
    "\r\n"
    "[PARAMETERS]\r\n"
    "code=4\r\n"
    "cover = 60\r\n"
    "xxold=1\r\n"
    "\r\n"
    "[MISCELLA-XX]\r\n"
    "Title=:\x84\x98\x85\x97\r\n"
    "[BS8007]\r\n"
    "MinSpacing=100\r\n"
    "[BS8007]\r\n"
    "MinSpacing=999\r\n"
)


@pytest.fixture
def tmpdir_local():
    TMP.mkdir(exist_ok=True)
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


def test_round_trip_is_byte_exact_including_0x85():
    assert IniFile.parse(SAMPLE).render() == SAMPLE


def test_disabled_and_protection_entries_hidden():
    ini = IniFile.parse(SAMPLE)
    names = [s["name"] for s in ini.sections()]
    assert "MISC" not in names
    assert ini.section("PARAMETERS") == {"code": "4", "cover": "60"}
    assert ini.disabled_count() == 1          # xxold (xxProtection is never counted)
    with pytest.raises(SensitiveEntryError):
        ini.get("GENERAL", "xxProtection")


def test_first_duplicate_section_wins():
    ini = IniFile.parse(SAMPLE)
    assert ini.get("BS8007", "MinSpacing") == "100"
    assert ini.duplicate_sections() == ["BS8007"]


def test_set_existing_keeps_spacing_and_rest():
    ini = IniFile.parse(SAMPLE)
    old, line = ini.set("PARAMETERS", "cover", "40")
    assert (old, line) == ("60", "cover = 40")
    out = ini.render()
    assert out == SAMPLE.replace("cover = 60", "cover = 40")


def test_set_inserts_new_key_after_last_active_key():
    ini = IniFile.parse(SAMPLE)
    assert ini.set("PARAMETERS", "seismic", "1") == (None, "seismic=1")
    lines = ini.render().split("\r\n")
    assert lines[lines.index("cover = 60") + 1] == "seismic=1"
    assert IniFile.parse(ini.render()).get("PARAMETERS", "seismic") == "1"


def test_set_appends_missing_section():
    ini = IniFile.parse(SAMPLE)
    ini.set("STBATCH", "VAR01", "AMERICAN")
    assert ini.render().endswith("\r\n[STBATCH]\r\nVAR01=AMERICAN\r\n")


def test_set_refuses_protection_and_multiline():
    ini = IniFile.parse(SAMPLE)
    with pytest.raises(SensitiveEntryError):
        ini.set("GENERAL", "Protection", "Z")
    with pytest.raises(SensitiveEntryError):
        ini.set("LICENCE", "key", "1")
    with pytest.raises(ValueError):
        ini.set("PARAMETERS", "code", "4\r\n[EVIL]")


@pytest.mark.parametrize("code, ch", [("44", ","), ("59", ";"), ("9", "\t"), (None, ","), ("x", ",")])
def test_delimiter_from_ascii(code, ch):
    assert delimiter_from_ascii(code) == ch


def test_write_keeps_one_time_backup(tmpdir_local):
    path = tmpdir_local / "colw.ini"
    path.write_bytes(SAMPLE.encode("latin-1"))
    ini = read_ini(path)
    ini.set("PARAMETERS", "code", "5")
    backup = write_ini(path, ini)
    ini.set("PARAMETERS", "code", "6")
    write_ini(path, ini)
    assert backup.read_bytes() == SAMPLE.encode("latin-1")      # original preserved
    assert read_ini(path).get("PARAMETERS", "code") == "6"


# --- tools -------------------------------------------------------------------
server = pytest.importorskip("strap_mcp.server")


def test_tool_command_section_needs_confirmation(tmpdir_local, monkeypatch):
    monkeypatch.delenv("STRAP_MCP_READ_ONLY", raising=False)
    path = tmpdir_local / "strap.ini"
    path.write_bytes(b"[UTILITIES]\r\nNumMenus=0\r\n")
    r = server.atir_ini_set("strap", "UTILITIES", "Command1", "stbatch x", ini_path=str(path))
    assert r["ok"] is False and r["confirmation_required"]
    r = server.atir_ini_set("strap", "UTILITIES", "Command1", "stbatch x",
                            ini_path=str(path), confirm_command=True)
    assert r["ok"] and read_ini(path).get("UTILITIES", "Command1") == "stbatch x"


def test_tool_dry_run_does_not_write(tmpdir_local, monkeypatch):
    monkeypatch.setenv("STRAP_MCP_DRY_RUN", "1")
    path = tmpdir_local / "colw.ini"
    path.write_bytes(SAMPLE.encode("latin-1"))
    r = server.atir_ini_set("colw", "PARAMETERS", "cover", "40", ini_path=str(path))
    assert r["dry_run"] and r["old"] == "60"
    assert path.read_bytes() == SAMPLE.encode("latin-1")


def test_tool_read_only_refuses(tmpdir_local, monkeypatch):
    monkeypatch.setenv("STRAP_MCP_READ_ONLY", "1")
    r = server.atir_ini_set("colw", "PARAMETERS", "cover", "40",
                            ini_path=str(tmpdir_local / "colw.ini"))
    assert r["ok"] is False


def test_tool_refuses_protected_file():
    r = server.atir_ini_read(ini_path=r"C:\ATIR\LOCKUPD.ATR")
    assert "off-limits" in r["error"]


def test_tool_documentation_follows_file_name(tmpdir_local):
    path = tmpdir_local / "colw.ini"
    path.write_bytes(SAMPLE.encode("latin-1"))
    r = server.atir_ini_read(ini_path=str(path), section="PARAMETERS")
    assert r["values"]["cover"] == "60" and r["documented"] == {}


# --- optional corpus ---------------------------------------------------------
DEMO = os.environ.get("STRAP_DEMO_DIR")


@pytest.mark.skipif(not DEMO, reason="set STRAP_DEMO_DIR to an ATIR demo folder")
def test_install_ini_files_round_trip():
    install = Path(DEMO).parent
    files = [p for p in install.glob("*.ini") if not licence.is_protected(p)]
    assert files
    for p in files:
        raw = p.read_bytes().decode("latin-1")
        assert IniFile.parse(raw).render() == raw, p.name

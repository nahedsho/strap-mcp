"""strap_solve_diagnose: try the documented ways of solving, stop at the first
that writes RESLTnnn.DAT. A fake STBatch (python) stands in for STRAP."""

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from strap_mcp.solvediag import diagnose_solve

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows process behaviour")
TMP = Path(__file__).parent / "_tmp_solvediag"

FAKE = r'''
import sys, time
from pathlib import Path
mode = (Path(__file__).parent / "mode.txt").read_text().strip()
folder = Path.cwd()
import ctypes, msvcrt
def real_console():
    try:
        h = msvcrt.get_osfhandle(sys.stdin.fileno())
    except Exception:
        return False
    mode = ctypes.c_uint32()
    return bool(ctypes.windll.kernel32.GetConsoleMode(h, ctypes.byref(mode)))
console = real_console()
if mode == "always" or (mode == "console" and console):
    (folder / "RESLT001.DAT").write_bytes(b"results")
(folder / "seen.txt").write_text(f"console={console} cwd={folder}\n")
'''


@pytest.fixture
def kit():
    shutil.rmtree(TMP, ignore_errors=True)
    inst, model = TMP / "install", TMP / "model"
    inst.mkdir(parents=True)
    model.mkdir()
    (inst / "fake.py").write_text(FAKE)
    exe = inst / "STBatch.bat"
    exe.write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\r\n')
    for name in ("ZZMODEL.DIR", "GEOM001.DAT", "FORCE001.DAT"):
        (model / name).write_bytes(b"x")
    yield inst, exe, model
    shutil.rmtree(TMP, ignore_errors=True)


def test_stops_at_first_variant_that_solves(kit):
    inst, exe, model = kit
    (inst / "mode.txt").write_text("always")
    (model / "MATRX001.DAT").write_bytes(b"old backup")
    out = diagnose_solve(1, model, exe, inst, None, variants=("detached", "hosted"),
                         idle_s=5, capture=False, timeout_s=60)
    assert out["solved_by"] == "detached" and len(out["attempts"]) == 1
    assert out["attempts"][0]["solved"] is True
    assert "renamed" in out["attempts"][0]["actions"][0]       # no "Resume solution" prompt


def test_reports_every_attempt_and_falls_back_to_gui_advice(kit):
    inst, exe, model = kit
    (inst / "mode.txt").write_text("never")
    out = diagnose_solve(1, model, exe, inst, None, variants=("detached", "hosted"),
                         idle_s=5, capture=False, timeout_s=60)
    assert out["solved_by"] is None
    assert [a["variant"] for a in out["attempts"]] == ["detached", "hosted"]
    assert out["attempts"][1]["status"] == "skipped"
    assert "Solve' several models in series" in out["advice"]


@pytest.mark.skipif(not os.environ.get("STRAP_MCP_GUI_TESTS"),
                    reason="opens a console window; set STRAP_MCP_GUI_TESTS=1")
def test_console_variant_gives_stbatch_a_real_console(kit):
    inst, exe, model = kit
    (inst / "mode.txt").write_text("console")
    out = diagnose_solve(1, model, exe, inst, None, variants=("detached", "console"),
                         idle_s=5, capture=False, timeout_s=60)
    assert out["solved_by"] == "console", out
    assert "console=True" in (model / "seen.txt").read_text()
    assert "STRAP_MCP_CONSOLE=1" in out["advice"]

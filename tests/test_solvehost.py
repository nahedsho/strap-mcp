"""Experimental solver host: keep the solver's parent window alive.

Laptop (licensed STRAP): STBatch starts ``SOLVSCR.EXE MODEL001 HWND<STBatch's
window>`` and exits; the solver then waits forever with its parent gone. The
fake solver here behaves the same way: it reports progress to the parent
window and hangs if that window no longer exists. No visible window is opened.
"""

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from strap_mcp.solvehost import solve_hosted

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

TMP = Path(__file__).parent / "_tmp_solvehost"

FAKE_SOLVER = r'''
import ctypes, sys, time
from pathlib import Path
model, hwnd_arg = sys.argv[1], sys.argv[2]
assert model == "MODEL001" and hwnd_arg.startswith("HWND"), sys.argv
hwnd = int(hwnd_arg[4:])
user32 = ctypes.windll.user32
user32.IsWindow.argtypes = [ctypes.c_void_p]
user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
folder = Path.cwd()
(folder / "MATRX001.DAT").write_bytes(b"m")

class CDS(ctypes.Structure):
    _fields_ = [("dwData", ctypes.c_size_t), ("cbData", ctypes.c_ulong), ("lpData", ctypes.c_char_p)]

text = b"Creating matrix d.o.f 10 out of 10"
cds = CDS(7, len(text), text)
user32.SendMessageW(hwnd, 0x004A, 0, ctypes.addressof(cds))     # WM_COPYDATA to the parent
user32.SendMessageW(hwnd, 0x0400 + 5, 1, 2)                       # WM_USER+5
if not user32.IsWindow(hwnd):
    time.sleep(600)               # parent gone: wait forever, as on the laptop
time.sleep(1)
(folder / "RESLT001.DAT").write_bytes(b"results")
'''


@pytest.fixture
def model_folder():
    TMP.mkdir(exist_ok=True)
    inst = TMP / "inst"
    inst.mkdir()
    (inst / "fake_solver.py").write_text(FAKE_SOLVER)
    solver = inst / "SOLVSCR.bat"
    solver.write_text(f'@"{sys.executable}" "%~dp0fake_solver.py" %*\r\n')
    folder = TMP / "model"
    folder.mkdir()
    for name in ("GEOM001.DAT", "FORCE001.DAT"):
        (folder / name).write_bytes(b"x")
    yield folder, solver
    shutil.rmtree(TMP, ignore_errors=True)


def test_hosted_solve_completes_and_records_messages(model_folder):
    folder, solver = model_folder
    r = solve_hosted(1, folder, solver, idle_quick_s=15, done_quiet_s=1, poll_s=0.5,
                     capture=False, extra_watch=frozenset({"python.exe"}))
    assert r.status == "completed" and r.ok, r.summary()
    assert r.result_files == ["RESLT001.DAT"]
    assert r.command_line[1] == "MODEL001" and r.command_line[2].startswith("HWND")
    texts = [m.get("copydata", {}).get("text") for m in r.host_messages]
    assert "Creating matrix d.o.f 10 out of 10" in texts
    assert any(m["msg"] == hex(0x0405) and m["wparam"] == 1 for m in r.host_messages)


def test_fake_really_hangs_without_a_live_parent(model_folder):
    """Guard for the fake: with a dead parent handle (STBatch gone) it hangs."""
    folder, solver = model_folder
    p = subprocess.Popen([str(solver), "MODEL001", "HWND1"], cwd=str(folder),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(4)
        assert not (folder / "RESLT001.DAT").exists() and (folder / "MATRX001.DAT").exists()
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)


def test_refused_without_built_model(model_folder):
    folder, solver = model_folder
    (folder / "FORCE001.DAT").unlink()
    r = solve_hosted(1, folder, solver)
    assert r.status == "refused" and "FORCE001.DAT not found" in r.problems[0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atoms")
def test_registered_message_names_are_recorded():
    import ctypes
    from strap_mcp.solvehost import registered_message_name
    msg = ctypes.windll.user32.RegisterWindowMessageW("strap-mcp unit test")
    assert registered_message_name(msg) == "strap-mcp unit test"

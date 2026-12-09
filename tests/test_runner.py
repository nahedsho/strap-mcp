"""STBatch runner: GUI-program behaviour, with fake executables.

STBatch "returns to Windows mode" (stbatch.chm): the launched process can exit
while the solution continues in other processes, and input errors open message
boxes that wait for a click. These tests reproduce both, plus the pre-checks.
The fakes are Python scripts, so the watched process name is python.exe;
processes that already existed (this test run) are ignored by the runner.
"""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from strap_mcp.stbatch import (
    list_processes,
    parse_run_file,
    preflight,
    run_solve_then_reports,
    run_stbatch,
    split_solve_and_reports,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows process behaviour")

TMP = Path(__file__).parent / "_tmp_runner"
WATCH = frozenset({"python.exe"})
FAST = {"settle_s": 0.8, "poll_s": 0.3, "watch": WATCH, "timeout_s": 60}

# Launcher returns at once; a detached "solver" writes results after a delay.
EARLY_RETURN = r'''
import subprocess, sys
from pathlib import Path
run = Path(sys.argv[1])
solver = Path(__file__).with_name("solver.py")
subprocess.Popen([sys.executable, str(solver), str(run.parent)],
                 creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
sys.exit(4360770)
'''
SOLVER = r'''
import sys, time
from pathlib import Path
folder = Path(sys.argv[1])
(folder / "GEOM001.DAT").write_bytes(b"g")
time.sleep(3)
(folder / "RESLT001.DAT").write_bytes(b"results")
(folder / "out.csv").write_text("NODES\n1 , 0 , 0\n")
'''
# What the laptop showed for an unstable model: matrix assembled, no RESLT.
NO_RESULTS = r'''
import sys
from pathlib import Path
folder = Path(sys.argv[1]).parent
for name in ("GEOM001.DAT", "FORCE001.DAT", "MATRX001.DAT"):
    (folder / name).write_bytes(b"x")
sys.exit(4360770)
'''
ERR_PADDED = r'''
import sys
from pathlib import Path
folder = Path(sys.argv[1]).parent
(folder / "ERR1.LST").write_text("1  A  0.1  I  0.002\x04" + " " * 56 + "\n")
(folder / "ERR2.LST").write_text("")                     # empty: not an error
'''
HANGS = r'''
import time
time.sleep(600)          # like a message box waiting for a click
'''


def _install(name: str, script: str, extra: dict[str, str] | None = None) -> Path:
    folder = TMP / name
    folder.mkdir(parents=True)
    (folder / "fake.py").write_text(script)
    for fname, text in (extra or {}).items():
        (folder / fname).write_text(text)
    exe = folder / "STBatch.bat"
    exe.write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\r\n')
    return exe


def _model(name: str, run_text: str, inputs: tuple[str, ...] = ("g.dat",)) -> Path:
    work = TMP / f"{name}_work"
    work.mkdir(parents=True)
    for n in inputs:
        (work / n).write_text("REPLACE\n")
    run = work / "run.dat"
    run.write_text(run_text)
    return run


@pytest.fixture(autouse=True)
def clean():
    TMP.mkdir(exist_ok=True)
    yield
    shutil.rmtree(TMP, ignore_errors=True)


def test_parse_and_preflight(tmp_path=None):
    plan = parse_run_file("MODEL NEW T\nGEOM g.dat\nLOADS\nSOLVE\nREPORT r.rpt out.csv\n"
                          "REPORT x.rpt *.std head\nEND\n")
    assert plan.inputs == ["g.dat", "r.rpt", "x.rpt"] and plan.solve
    assert plan.report_outputs == ["out.csv"] and plan.prompting_reports
    TMP.mkdir(exist_ok=True)
    (TMP / "g.dat").write_text("x")
    problems = preflight(plan, TMP)
    assert "input file not found: r.rpt" in problems
    assert any("file dialog" in p for p in problems)


def test_waits_for_background_solver_and_ignores_returncode():
    exe = _install("early", EARLY_RETURN, {"solver.py": SOLVER})
    run = _model("early", "MODEL NEW T\nGEOM g.dat\nSOLVE\nREPORT g.dat out.csv\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, **FAST)
    assert r.returncode == 4360770                    # the laptop's value: not a success signal
    assert r.status == "completed" and r.ok, r.summary()
    assert r.result_files == ["RESLT001.DAT"] and r.missing_outputs == []
    assert r.seconds >= 3


def test_solve_without_results_is_failure():
    exe = _install("nores", NO_RESULTS)
    run = _model("nores", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, **FAST)
    assert r.status == "failed" and not r.ok
    assert r.missing_outputs == ["solution results (RESLTnnn.DAT)"]
    assert r.result_files == ["FORCE001.DAT"]                # FORCE alone is not a solution
    assert "did not finish" in r.problems[0] and "MODEL GRID" in r.problems[0]


def test_error_files_are_cleaned_and_empty_ones_ignored():
    exe = _install("err", ERR_PADDED)
    run = _model("err", "MODEL NEW T\nGEOM g.dat\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, **FAST)
    assert r.status == "failed" and r.fresh_errors == ["ERR1.LST"]
    assert r.error_text == {"ERR1.LST": "1  A  0.1  I  0.002"}


def test_message_box_like_hang_returns_stalled():
    exe = _install("hang", HANGS)
    run = _model("hang", "MODEL NEW T\nGEOM g.dat\nEND\n")
    try:
        r = run_stbatch(run, exe, cwd=run.parent, idle_s=4, **FAST)
        assert r.status == "stalled" and not r.ok
        assert r.seconds < 30 and not r.still_running          # ended, not left open
        assert r.ended_processes and all(e["stopped"] for e in r.ended_processes)
        assert "waiting for input" in r.problems[0] and "were ended" in r.problems[0]
    finally:
        for pid in list_processes(WATCH):
            if pid not in _BASELINE:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        time.sleep(0.5)


def test_refused_before_launch():
    exe = _install("never", "raise SystemExit('must not run')")
    run = _model("missing", "MODEL NEW T\nGEOM nothere.dat\nEND\n", inputs=())
    r = run_stbatch(run, exe, cwd=run.parent, **FAST)
    assert r.status == "refused" and r.returncode is None
    assert r.problems == ["input file not found: nothere.dat"]


_BASELINE = set(list_processes(WATCH))


# Real STBatch (laptop): SOLVE starts the solver and STBatch goes straight on to
# REPORT, so a report in the same run file is written before the results exist.
RACY = r'''
import subprocess, sys
from pathlib import Path
run = Path(sys.argv[1]); folder = run.parent
solver = Path(__file__).with_name("solver2.py")
for line in run.read_text().splitlines():
    t = line.split()
    if not t:
        continue
    if t[0] == "MODEL" and t[1] == "NEW":
        (folder / "GEOM001.DAT").write_bytes(b"g")
    elif t[0] == "SOLVE":
        subprocess.Popen([sys.executable, str(solver), str(folder)],
                         creationflags=subprocess.DETACHED_PROCESS)
    elif t[0] == "REPORT":
        has = (folder / "RESLT001.DAT").exists()
        (folder / t[2]).write_text(f"NODES\n1 , 0 , 0\nresults={has}\n")
'''
SOLVER2 = r'''
import sys, time
from pathlib import Path
time.sleep(2)
(Path(sys.argv[1]) / "RESLT001.DAT").write_bytes(b"r")
'''


def test_report_runs_after_the_solution():
    exe = _install("racy", RACY, {"solver2.py": SOLVER2})
    run = _model("racy", "MODEL NEW T\nGEOM g.dat\nSOLVE\nREPORT g.dat out.csv\nEND\n")
    r = run_solve_then_reports(run, exe, cwd=run.parent, **FAST)
    assert r.status == "completed" and r.ok, r.summary()
    assert (run.parent / "out.csv").read_text().endswith("results=True\n")
    assert [p["status"] for p in r.phases] == ["completed", "completed"]
    assert (run.parent / "run_report.dat").read_text().splitlines()[0] == "MODEL 1"
    assert r.result_files == ["RESLT001.DAT"]


def test_split_run_file():
    first, second = split_solve_and_reports(
        "MODEL 3 DIR C:\\m\nLOADS\nSOLVE\nREPORT a.rpt a.csv\nREPORT b.rpt b.csv\nEND\n")
    assert first == "MODEL 3 DIR C:\\m\nLOADS\nSOLVE\nEND\n"
    assert second == "{model}\nREPORT a.rpt a.csv\nREPORT b.rpt b.csv\nEND\n"
    assert split_solve_and_reports("MODEL 1\nREPORT a b\nEND\n")[1] is None


def test_existing_model_needs_its_files():
    TMP.mkdir(exist_ok=True)
    folder = TMP / "copy"
    folder.mkdir()
    plan = parse_run_file("MODEL 1\nSOLVE\nEND\n")
    assert "GEOM001.DAT not found" in preflight(plan, folder)[0]
    (folder / "GEOM001.DAT").write_bytes(b"g")
    assert "FORCE001.DAT" in preflight(plan, folder)[0]           # laptop: IO-09
    assert preflight(parse_run_file("MODEL 1\nLOADS\nSOLVE\nEND\n"), folder) == []


def test_single_call_reproduces_the_laptop_race():
    """Guard for the fake itself: without the split the report has no results."""
    exe = _install("racy1", RACY, {"solver2.py": SOLVER2})
    run = _model("racy1", "MODEL NEW T\nGEOM g.dat\nSOLVE\nREPORT g.dat out.csv\nEND\n")
    run_stbatch(run, exe, cwd=run.parent, **FAST)
    assert (run.parent / "out.csv").read_text().endswith("results=False\n")


# Laptop 0.2.3: SOLVSCR.exe stayed open for minutes, using CPU, writing nothing.
SPINS = r'''
import sys, time
from pathlib import Path
(Path(sys.argv[1]).parent / "MATRX001.DAT").write_bytes(b"m")
end = time.time() + 600
while time.time() < end:          # busy, like a solver window that never finishes
    pass
'''
# A solver that finishes but leaves its window open (waits for a click).
DONE_BUT_OPEN = r'''
import sys, time
from pathlib import Path
folder = Path(sys.argv[1]).parent
(folder / "GEOM001.DAT").write_bytes(b"g")
time.sleep(1)
(folder / "RESLT001.DAT").write_bytes(b"r")
time.sleep(600)
'''


def test_busy_cpu_without_files_is_stalled_and_ended():
    exe = _install("spin", SPINS)
    run = _model("spin", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, idle_s=4, **FAST)
    assert r.status == "stalled" and r.seconds < 30, r.summary()
    assert r.ended_processes and not r.still_running
    assert any(p["cpu_s"] > 0 for p in r.processes_seen)          # CPU did not count
    assert "MATRX001.DAT" in r.created_or_modified


def test_results_written_window_left_open_is_completed():
    exe = _install("open", DONE_BUT_OPEN)
    run = _model("open", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, idle_s=60, done_quiet_s=3, **FAST)
    assert r.status == "completed" and r.ok, r.summary()
    assert r.seconds < 30 and r.ended_processes
    assert "window stayed open" in r.problems[0]


# STBatch started from the install folder: the model is reached through DIR.
FROM_INSTALL = r'''
import os, sys
from pathlib import Path
run = Path(sys.argv[1])
assert Path(os.getcwd()).name == "inst", os.getcwd()          # launched from the install dir
for line in run.read_text().splitlines():
    t = line.split()
    if t and t[0] == "MODEL":
        folder = Path(t[3])                                       # MODEL NEW DIR folder title
        (folder / "GEOM001.DAT").write_bytes(b"g")
    elif t and t[0] == "REPORT":
        Path(t[2]).write_text("NODES\n1 , 0 , 0\n")               # absolute output path
'''


def test_launch_from_install_folder_uses_dir():
    exe = _install("inst", FROM_INSTALL)
    run = _model("inst", "MODEL NEW T\nGEOM g.dat\nREPORT g.dat out.csv\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, launch_dir=exe.parent, **FAST)
    assert r.status == "completed" and r.ok, r.summary()
    text = run.read_text().splitlines()
    assert text[0] == f"MODEL NEW DIR {run.parent} T"
    assert text[2] == f"REPORT {run.parent / 'g.dat'} {run.parent / 'out.csv'}"
    assert {"GEOM001.DAT", "out.csv"} <= set(r.created_or_modified)


# What the laptop showed in 0.2.4: SOLVSCR idle (0.1 s CPU in 180 s), nothing
# written. Here the "solver" shows a real Windows message box and waits.
MSGBOX = r'''
import ctypes, sys
from pathlib import Path
(Path(sys.argv[1]).parent / "MATRX001.DAT").write_bytes(b"m")
ctypes.windll.user32.MessageBoxW(0, "[strap-mcp test window, not a STRAP error] Unit 4=FORCE001.DAT  IO-09 No such file",
                                 "strap-mcp TEST (not STRAP) - probe", 0x10)
'''


@pytest.mark.skipif(not os.environ.get("STRAP_MCP_GUI_TESTS"),
                    reason="opens visible windows; set STRAP_MCP_GUI_TESTS=1")
def test_stall_captures_window_text_and_screenshot_before_ending():
    exe = _install("msg", MSGBOX)
    run = _model("msg", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, idle_s=600, **FAST)
    assert r.status == "stalled" and r.stall_kind == "message_box", r.summary()
    assert r.seconds < 20                                   # not after idle_s
    first = [e for e in r.timeline if e.get("title") == "strap-mcp TEST (not STRAP) - probe"]
    assert first and first[0]["t_s"] < 5 and Path(first[0]["screenshot"]).is_file()
    box = [w for w in r.windows if w.get("title") == "strap-mcp TEST (not STRAP) - probe"]
    assert box and "IO-09 No such file" in "\n".join(box[0]["texts"])
    shot = Path(box[0]["screenshot"])
    assert shot.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" and shot.parent == run.parent
    assert "IO-09" in r.error_text["window: strap-mcp TEST (not STRAP) - probe"]
    assert r.ended_processes and "message box is waiting" in r.problems[0]


@pytest.mark.skipif(not os.environ.get("STRAP_MCP_GUI_TESTS"),
                    reason="opens visible windows; set STRAP_MCP_GUI_TESTS=1")
def test_capture_can_be_switched_off():
    exe = _install("msg_off", MSGBOX)
    run = _model("msg_off", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, idle_s=4, capture=False, **FAST)
    assert r.status == "stalled" and r.windows == [] and r.ended_processes


def test_assembly_progress_from_the_laptop_window():
    """Texts captured on the laptop (MCP_test11): assembly done, nothing after."""
    from strap_mcp.stbatch import assembly_progress
    texts = ["Matrix assembly and decomposition stage", "Nodal bandwith:", "1230", ",optimised",
             "41", "D.o.f. bandwidth:", "125", "Total no. of d.o.f.:", "3689",
             "Creating matrix d.o.f", "3689", "out of", "3689"]
    assert assembly_progress([{"title": "STRAP solver - CP test11", "texts": texts}]) == (3689, 3689)
    assert assembly_progress([{"title": "x", "texts": ["OK"]}]) is None





def test_idle_processes_stop_after_idle_quick_not_idle_s():
    exe = _install("quick", HANGS)
    run = _model("quick", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, idle_s=600, idle_quick_s=5, **FAST)
    assert r.status == "stalled" and r.stall_kind == "waiting_for_input", r.summary()
    assert r.seconds < 25 and r.ended_processes


# Laptop 0.2.7: the solver window went blank - its program froze and stopped
# redrawing. The fake draws a window, then blocks without pumping messages.
FROZEN = r'''
import sys, time, tkinter
from pathlib import Path
(Path(sys.argv[1]).parent / "MATRX001.DAT").write_bytes(b"m")
root = tkinter.Tk()
root.title("strap-mcp TEST (not STRAP) - frozen")
tkinter.Label(root, text="Creating matrix d.o.f 3689 out of 3689").pack()
root.update()
time.sleep(600)                       # blocked: no messages processed any more
'''


@pytest.mark.skipif(not os.environ.get("STRAP_MCP_GUI_TESTS"),
                    reason="opens visible windows; set STRAP_MCP_GUI_TESTS=1")
def test_frozen_window_is_reported_with_process_details():
    pytest.importorskip("tkinter")
    exe = _install("frozen", FROZEN)
    run = _model("frozen", "MODEL NEW T\nGEOM g.dat\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=run.parent, idle_s=600, idle_quick_s=12, **FAST)
    assert r.status == "stalled" and r.stall_kind == "waiting_for_input", r.summary()
    win = [w for w in r.windows if w.get("title") == "strap-mcp TEST (not STRAP) - frozen"]
    assert win and win[0]["responding"] is False and "not responding" in win[0]["note"]
    assert win[0]["screenshot_method"] == "screen"
    solver = [d for d in r.process_details if "fake.py" in " ".join(d.get("cmdline", []))]
    assert solver and solver[0]["cwd"] and "threads" in solver[0]

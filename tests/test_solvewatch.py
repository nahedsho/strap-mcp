"""strap_watch_solve: lists new processes of the STRAP folder (read-only)."""

import subprocess
import sys
from pathlib import Path

import pytest

from strap_mcp.solvewatch import watch_solver

psutil = pytest.importorskip("psutil")


def test_watch_records_new_process_with_cmdline():
    strap_dir = Path(sys.executable).resolve().parent      # stands in for C:\STRAP1
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)", "MODEL001"])
    try:
        out = watch_solver(strap_dir, duration_s=6, poll_s=0.05, stop_after_idle_s=0.5)
    finally:
        proc.wait()
    # the child may have started before the first poll: started again inside the window
    if not any(p["pid"] == proc.pid for p in out["processes"]):
        import threading
        t = threading.Timer(0.3, lambda: subprocess.run([sys.executable, "-c", "import time; time.sleep(1)", "MODEL001"]))
        t.start()
        out = watch_solver(strap_dir, duration_s=6, poll_s=0.05, stop_after_idle_s=0.5)
        t.join()
    assert out["ok"]
    assert any("MODEL001" in (p.get("cmdline") or []) for p in out["processes"])
    assert out["tree"]


def test_watch_nothing_seen():
    out = watch_solver(Path(__file__).parent, duration_s=0.3, poll_s=0.1)
    assert not out["ok"] and "note" in out

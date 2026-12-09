"""Background STBatch jobs and the detached launch.

Laptop findings: the MCP client gave up after 140 s while a solve was still
being watched, and the solver froze at "Creating matrix d.o.f N out of N" when
STBatch inherited the MCP server's stdio (stdin is the protocol pipe).
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from strap_mcp import jobs, licence, stbatch

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows process behaviour")
server = pytest.importorskip("strap_mcp.server")

TMP = Path(__file__).parent / "_tmp_jobs"

SLOW = r'''
import sys, time
from pathlib import Path
import os
data = sys.stdin.read()            # must be EOF at once (DEVNULL), never the MCP pipe
time.sleep(float(os.environ.get("FAKE_SLEEP", "3")))
(Path(sys.argv[1]).parent / "out.csv").write_text("NODES\n1 , 0 , 0\n" + data)
'''


@pytest.fixture
def slow_install(monkeypatch):
    TMP.mkdir(exist_ok=True)
    inst = TMP / "install"
    inst.mkdir()
    (inst / "fake.py").write_text(SLOW)
    exe = inst / "STBatch.bat"
    exe.write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\r\n')
    work = TMP / "work"
    work.mkdir()
    (work / "r.rpt").write_text("[REPORT]\n")
    (work / "GEOM001.DAT").write_bytes(b"g")                 # model 1 exists
    monkeypatch.setenv("STRAP_HOME", str(inst))
    for var in ("STRAP_MCP_DRY_RUN", "STRAP_MCP_READ_ONLY", "STRAP_MCP_LICENCE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(server.Config, "_discover", lambda self: setattr(self, "stbatch_exe", exe))
    licence.declare("trial")
    yield work
    done = jobs.active()
    if done:
        done.done.wait(30)
    licence.clear()
    shutil.rmtree(TMP, ignore_errors=True)


def test_launch_is_detached_from_server_stdio(monkeypatch):
    seen = {}

    class Spy:
        def __init__(self, args, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop here")

    monkeypatch.setattr(stbatch.subprocess, "Popen", Spy)
    TMP.mkdir(exist_ok=True)
    run = TMP / "run.dat"
    run.write_text("END\n")
    try:
        with pytest.raises(RuntimeError):
            stbatch.run_stbatch(run, Path("STBatch.exe"), cwd=TMP)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["stdout"] is subprocess.DEVNULL and seen["stderr"] is subprocess.DEVNULL


def test_long_run_returns_job_and_finishes_in_background(slow_install):
    work = slow_install
    run_text = "MODEL 1\nREPORT r.rpt out.csv\nEND\n"
    first = server.strap_run(run_file_text=run_text, model_dir=str(work), wait_s=0.5)
    assert first["status"] == "running" and first["job_id"] and "strap_job_status" in first["next"]

    busy = server.strap_run(run_file_text=run_text, model_dir=str(work), wait_s=0.5)
    assert busy["status"] == "busy" and busy["job_id"] == first["job_id"]

    final = server.strap_job_status(job_id=first["job_id"], wait_s=60)
    assert final["status"] == "completed" and final["ok"], final
    assert final["job_id"] == first["job_id"] and "out.csv" in final["created_or_modified"]
    assert (work / "out.csv").read_text() == "NODES\n1 , 0 , 0\n"     # stdin gave nothing
    assert server.strap_job_status(job_id="nope")["ok"] is False


def test_short_run_returns_result_directly(slow_install):
    work = slow_install
    r = server.strap_run(run_file_text="MODEL 1\nREPORT r.rpt out.csv\nEND\n",
                         model_dir=str(work), wait_s=60)
    assert r["status"] == "completed" and r["ok"] and r["job_id"]
    assert server.strap_job_status()["job_id"] == r["job_id"]        # latest job


def test_stop_job_ends_only_our_processes(slow_install, monkeypatch):
    work = slow_install
    monkeypatch.setenv("FAKE_SLEEP", "30")
    first = server.strap_run(run_file_text="MODEL 1\nREPORT r.rpt out.csv\nEND\n",
                             model_dir=str(work), wait_s=2.5)      # one poll has seen it
    assert first["status"] == "running"
    stopped = server.strap_stop_job()
    assert stopped["stopped"] and all(s["stopped"] for s in stopped["stopped"])
    final = server.strap_job_status(job_id=first["job_id"], wait_s=60)
    assert final["status"] == "failed" and "out.csv" in final["missing_outputs"]


def test_dry_run_works_without_strap(monkeypatch):
    """Local testing on a machine without STRAP: the run file is written, nothing runs."""
    folder = TMP / "dry"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        monkeypatch.setenv("STRAP_MCP_DRY_RUN", "1")
        monkeypatch.delenv("STRAP_HOME", raising=False)
        monkeypatch.setattr(server.Config, "_discover", lambda self: None)
        r = server.strap_run(run_file_text="MODEL 1\nEND\n", model_dir=str(folder))
        assert r["ok"] and r["dry_run"] and (folder / "run.dat").is_file()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


def test_health_reports_version():
    from strap_mcp import __version__
    h = server.strap_health()
    assert h["version"] == __version__ and "strap_solve_hosted" in " ".join(h["solve_tools"])

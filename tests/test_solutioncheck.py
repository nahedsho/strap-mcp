"""A written RESLTnnn.DAT is not proof of a solution.

Seen on real STRAP: zero stiffness at all 428 d.o.f. of a wall model, all
restrained, RESLT001.DAT full of not-a-number values, and a report of zeros and
ones. For another model STBatch crashed (0xC0000409) during the report and left
a file with the load case names only. The files here are built in STRAP's record
format; the programs are fakes.
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from strap_mcp import stbatch
from strap_mcp.solutioncheck import check_solution, explain, read_warnings, total_dof
from strap_mcp.stbatch import crash_text, run_solve_then_reports, run_stbatch
from strap_mcp.strapresults import combine, design_tables, parse_combinations, parse_results

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows process behaviour")
TMP = Path(__file__).parent / "_tmp_solutioncheck"
FAST = {"settle_s": 0.8, "poll_s": 0.3, "watch": frozenset({"python.exe"}), "timeout_s": 60}
NAN = b"\x00\x00\xc0\x7f"


def err_file(dofs) -> bytes:
    """ERRnnn.TMP: title and count records, then one 96-byte record per warning."""
    def record(text: bytes) -> bytes:
        return (struct.pack("<H", len(text)) + text).ljust(96, b"\x00")
    out = record(b"Warning messages")
    out += (b" " * 4 + struct.pack("<I", len(dofs))).ljust(96, b"\x00")
    for node, d in dofs:
        out += record(f"Zero stiffness at node {node:<5} in dof x{d}  . Dof was restrained".encode())
    return out


def reslt_file(cases: int, nodes: int, nans: int = 0) -> bytes:
    # values are not 4-aligned in the file, as in STRAP's
    return (struct.pack("<2H", cases, nodes) + b"\x01\x20" + struct.pack("<20f", *[1.5] * 20)
            + NAN * nans)


@pytest.fixture
def folder():
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir()
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


def write(folder, dofs, nodes, nans=0, nkprog=0):
    (folder / "NUMB.ERR").write_text(f"NKPROG=           {nkprog}NHI= {nodes}\n")
    if dofs:
        (folder / "ERR001.TMP").write_bytes(err_file(dofs))
    (folder / "RESLT001.DAT").write_bytes(reslt_file(1, nodes, nans))


def all_dofs(nodes, directions):
    return [(n, d) for n in range(1, nodes + 1) for d in directions]


# --- the check itself ---------------------------------------------------------------
def test_clean_results_are_ok(folder):
    write(folder, [], 10)
    c = check_solution(folder, 1)
    assert c == {"status": "ok"} and explain(c) is None


def test_reads_the_warning_records(folder):
    write(folder, [(2, 1), (10, 6)], 10)
    assert read_warnings(folder / "ERR001.TMP") == [
        "Zero stiffness at node 2 in dof x1 . Dof was restrained",
        "Zero stiffness at node 10 in dof x6 . Dof was restrained"]


def test_zero_stiffness_everywhere_is_invalid(folder):
    write(folder, all_dofs(9, range(1, 7)), 10)
    known = check_solution(folder, 1, dof=54)
    assert known["status"] == "invalid" and "54 of 54 d.o.f." in known["reasons"][0]
    estimated = check_solution(folder, 1)                  # solved earlier: no solver window
    assert estimated["status"] == "invalid" and "54 of at most 60" in estimated["reasons"][0]
    assert "NOT usable" in explain(known)


def test_grid_has_three_dof_per_node(folder):
    write(folder, all_dofs(9, (3, 4, 5)), 10, nkprog=3)
    assert check_solution(folder, 1)["status"] == "invalid"
    # The same directions in a space model: a plane frame, stiff in its plane.
    write(folder, all_dofs(9, (3, 4, 5)), 10, nkprog=0)
    assert check_solution(folder, 1)["status"] == "warnings"


@pytest.mark.parametrize("directions", [(4, 5, 6), (3, 4, 5, 6), (6,)])
def test_local_singularities_are_only_a_warning(folder, directions):
    """Pinned space truss, plane truss in space, no drilling stiffness."""
    write(folder, all_dofs(10, directions), 10)
    for dof in (None, 60):
        c = check_solution(folder, 1, dof)
        assert c["status"] == "warnings" and "harmless" in explain(c)


def test_nan_values_are_invalid_without_warnings(folder):
    write(folder, [], 10, nans=12)
    c = check_solution(folder, 1)
    assert c["status"] == "invalid" and c["nan_values"] == 12
    write(folder, [], 10, nans=1)                            # two halves of ordinary numbers
    assert check_solution(folder, 1)["status"] == "ok"


def test_warnings_of_an_earlier_solve_are_ignored(folder):
    write(folder, all_dofs(10, range(1, 7)), 10)
    old = time.time() - 600
    os.utime(folder / "ERR001.TMP", (old, old))
    assert check_solution(folder, 1)["status"] == "ok"
    assert check_solution(folder, 1, fresh={"RESLT001.DAT"})["status"] == "ok"
    assert check_solution(folder, 1, fresh={"RESLT001.DAT", "ERR001.TMP"})["status"] == "invalid"


def test_missing_results_are_unknown(folder):
    assert check_solution(folder, 1)["status"] == "unknown"


def test_total_dof_from_the_solver_window():
    assert total_dof([{"texts": ["Total no. of d.o.f.:", "428", "Solving"]}]) == 428
    assert total_dof([{"texts": ["Warning messages"]}, {}]) is None


# --- crash codes --------------------------------------------------------------------
def test_crash_codes():
    assert crash_text(3221226505).startswith("0xC0000409")
    assert crash_text(-1073741819) == "0xC0000005, access violation"
    for code in (None, 0, 1, 4360770, 4360802):                # STBatch's usual ones
        assert crash_text(code) is None


# --- the runner ---------------------------------------------------------------------
def install(folder, script):
    inst, work = folder / "inst", folder / "work"
    inst.mkdir()
    work.mkdir()
    (inst / "fake.py").write_text(script)
    exe = inst / "STBatch.bat"
    exe.write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\r\n')
    for name in ("ZZMODEL.DIR", "GEOM001.DAT", "FORCE001.DAT", "r.rpt"):
        (work / name).write_bytes(b"x")
    return exe, work


def run_file(work, text):
    run = work / "run.dat"
    run.write_text(text)
    return run


def solver(dofs, nodes, stay_open=False):
    """A fake STBatch that solves with these warnings."""
    return ("import sys, time\nfrom pathlib import Path\n"
            "folder = Path(sys.argv[1]).parent\n"
            f"(folder / 'ERR001.TMP').write_bytes({err_file(dofs)!r})\n"
            f"(folder / 'RESLT001.DAT').write_bytes({reslt_file(1, nodes)!r})\n"
            + ("time.sleep(600)\n" if stay_open else ""))


CRASH = r'''
import os, sys
from pathlib import Path
folder = Path(sys.argv[1]).parent
(folder / "out.csv").write_text("LOADS\n1 , DEAD\n2 , LIVE\n")
os._exit(-1073740791)
'''


@windows_only
def test_crash_is_a_failure_even_with_the_output_written(folder):
    exe, work = install(folder, CRASH)
    r = run_stbatch(run_file(work, "MODEL 1\nREPORT r.rpt out.csv\nEND\n"), exe, cwd=work, **FAST)
    assert r.status == "failed" and not r.ok and not r.missing_outputs, r.summary()
    assert "crashed (0xC0000409" in r.problems[0]
    assert "crashed" in r.summary()["returncode_note"]


@windows_only
def test_meaningless_solution_fails_and_stops_the_reports(folder):
    exe, work = install(folder, solver(all_dofs(9, range(1, 7)), 10))
    r = run_solve_then_reports(
        run_file(work, "MODEL 1\nSOLVE\nREPORT r.rpt out.csv\nEND\n"), exe, cwd=work, **FAST)
    assert r.status == "failed" and not r.ok, r.summary()
    assert r.solution_check["status"] == "invalid" and len(r.phases) == 1
    assert "no usable results" in r.problems[-1]


def show_box(monkeypatch, title, dof):
    """The windows real STRAP showed, without opening any."""
    wins = [{"pid": 1, "title": title, "class": "#32770", "texts": ["Print", "Continue"]},
            {"pid": 1, "title": "STRAP solver", "class": "X",
             "texts": ["Total no. of d.o.f.:", str(dof)]}]
    monkeypatch.setattr(stbatch, "list_windows", lambda pids: wins if pids else [])
    monkeypatch.setattr(stbatch, "capture_windows", lambda pids, folder, tag: wins)
    monkeypatch.setattr(stbatch, "screenshot", lambda *a: None)


@windows_only
def test_warning_box_after_results(folder, monkeypatch):
    show_box(monkeypatch, "Warning messages", 60)
    exe, work = install(folder, solver([(3, 6)], 10, stay_open=True))
    run = run_file(work, "MODEL 1\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=work, msgbox_grace_s=1.5, **FAST)
    assert r.status == "completed" and r.ok, r.summary()
    assert r.solution_check["status"] == "warnings" and "1 warning(s)" in r.problems[0]
    assert r.solution_check["total_dof"] == 60
    assert r.ended_processes and not r.still_running


@windows_only
def test_another_box_after_results_is_still_a_stall(folder, monkeypatch):
    show_box(monkeypatch, "Error", 60)
    exe, work = install(folder, solver([], 10, stay_open=True))
    run = run_file(work, "MODEL 1\nSOLVE\nEND\n")
    r = run_stbatch(run, exe, cwd=work, msgbox_grace_s=1.5, **FAST)
    assert r.status == "stalled" and not r.ok
    assert "after writing results" in r.problems[0] and "no results" not in r.problems[0]


@windows_only
def test_process_started_while_ending_is_ended_too(folder, monkeypatch):
    """solve2.exe left an outp.exe behind that blocked the next run."""
    exe, work = install(folder, solver([], 10, stay_open=True))
    real, late = stbatch.stop_live, []

    def stop_and_spawn():
        stopped = real()
        if not late:
            late.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"]))
        return stopped

    monkeypatch.setattr(stbatch, "stop_live", stop_and_spawn)
    try:
        r = run_stbatch(run_file(work, "MODEL 1\nSOLVE\nEND\n"), exe, cwd=work,
                        done_quiet_s=1, capture=False, **FAST)
        assert late[0].wait(timeout=5) is not None
        entry = next(e for e in r.ended_processes if e["pid"] == late[0].pid)
        assert entry["stopped"] and "while the run was being ended" in entry["note"]
        assert not r.still_running
    finally:
        for p in late:
            p.kill()


@windows_only
@pytest.mark.parametrize("dofs, solved", [(all_dofs(9, range(1, 7)), None), ([(3, 6)], "detached")])
def test_diagnose_counts_only_usable_results(folder, dofs, solved):
    from strap_mcp.solvediag import diagnose_solve
    exe, work = install(folder, solver(dofs, 10))
    out = diagnose_solve(1, work, exe, exe.parent, None, variants=("detached", "hosted"),
                         idle_s=5, capture=False, timeout_s=60)
    assert out["solved_by"] == solved and len(out["attempts"]) == 1
    a = out["attempts"][0]
    assert a["results_written"] is True and a["solved"] is bool(solved)
    assert ("NOT usable" in out["advice"]) is (solved is None)


# --- reading results ----------------------------------------------------------------
ONLY_LOADS = "LOADS\n1 , DEAD\n2 , LIVE\n"
ROWS = ONLY_LOADS + "REACTIONS\n1 , 1 , 0 , 0 , 5 , 0 , 0 , 0\n1 , 2 , 0 , 0 , 3 , 0 , 0 , 0\n"


def test_results_without_rows_say_so():
    r = parse_results(ONLY_LOADS)
    for call in (lambda: combine(r, parse_combinations(["1 1.4 2 1.6"])),
                 lambda: design_tables(r, {})):
        with pytest.raises(ValueError, match="no result rows"):
            call()


def test_all_zero_results_are_remarked():
    assert parse_results(ROWS).remarks() == []
    zero = parse_results(ONLY_LOADS + "DEFLECTIONS\n1 , 1 , 0 , 0 , 0.0 , 0 , 0 , 0\n")
    assert "deflections are exactly zero" in zero.remarks()[0]


@pytest.fixture
def read(folder, monkeypatch):
    """strap_read_results with the STBatch run replaced: read(csv text, run summary)."""
    server = pytest.importorskip("strap_mcp.server")
    monkeypatch.setattr(server, "_prepare_run", lambda text, model_dir, **k: {
        "run_path": folder / "run.dat", "directory": folder, "actions": []})

    def call(csv_text, **run):
        def fake_run(run_path, directory):
            if csv_text is not None:
                (folder / "mcp_results_001.csv").write_text(csv_text)
            return {"status": "completed", "ok": True, "returncode": 4360770, "problems": [],
                    "missing_outputs": [], **run}
        monkeypatch.setattr(server, "_run_now", fake_run)
        return server.strap_read_results(model=1, model_dir=str(folder),
                                         combinations_json=json.dumps(["1 1.4 2 1.6"]))
    return call


def test_read_results_good(folder, read):
    write(folder, [], 10)
    r = read(ROWS)
    assert r["ok"] and r["combinations"]["C1"]["reaction_sum"][2] == pytest.approx(11.8)
    assert r["solution_check"]["status"] == "ok"


def test_read_results_after_a_crash(folder, read):
    write(folder, [], 10)
    r = read(ONLY_LOADS, status="failed", ok=False, returncode=3221226505)
    assert r["ok"] is False
    assert "crashed" in r["error"] and "no result rows" in r["error"]


def test_read_results_of_a_meaningless_solution(folder, read):
    write(folder, all_dofs(9, range(1, 7)), 10, nans=12)
    r = read(ROWS)
    assert r["ok"] is False and r["status"] == "failed" and "NOT usable" in r["error"]


def test_read_results_never_reads_an_older_file(folder, read):
    write(folder, [], 10)
    (folder / "mcp_results_001.csv").write_text(ROWS)
    r = read(None, status="failed", ok=False, missing_outputs=["mcp_results_001.csv"])
    assert r["ok"] is False and "earlier run" in r["error"] and "reaction_sums" not in r

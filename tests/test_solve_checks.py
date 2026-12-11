"""Pre-solve checks from the STRAP 2023 manual: a batch solve waits for the
user when STRAP is already open (2.5.3.3), when an interrupted-solution backup
makes STRAP offer 'Resume solution' (5 / Setup 'Backup time'), or when the
model list ZZMODEL.DIR is missing (2.3.11)."""

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from strap_mcp.stbatch import running_strap_programs, solve_checks

TMP = Path(__file__).parent / "_tmp_solve_checks"


@pytest.fixture
def home():
    TMP.mkdir(exist_ok=True)
    (TMP / "ZZMODEL.DIR").write_bytes(b"list")
    (TMP / "GEOM001.DAT").write_bytes(b"g")
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


def test_no_checks_without_solve(home):
    assert solve_checks("1", False, home, None) == ([], [])


def test_running_strap_is_found_by_program_folder():
    # this test's own python counts as "running from the install folder"
    found = running_strap_programs(Path(sys.executable).parent)
    assert any(r["pid"] == os.getpid() for r in found)
    problems, _ = solve_checks("NEW", True, TMP, Path(sys.executable).parent)
    assert problems and "Close STRAP" in problems[0]


def test_interrupted_backup_blocks_and_can_be_renamed(home):
    (home / "MATRX001.DAT").write_bytes(b"m")
    problems, _ = solve_checks("1", True, home, None)
    assert len(problems) == 1 and "Resume solution" in problems[0]
    problems, actions = solve_checks("1", True, home, None, clear_solver_backup=True)
    assert problems == [] and "renamed" in actions[0]
    assert (home / "MATRX001.DAT.mcp-bak").is_file() and not (home / "MATRX001.DAT").exists()


def test_matrix_kept_by_a_finished_solve_is_fine(home):
    (home / "MATRX001.DAT").write_bytes(b"m")
    time.sleep(0.05)
    (home / "RESLT001.DAT").write_bytes(b"r")            # results newer: "Save matrix"
    assert solve_checks("1", True, home, None) == ([], [])


def test_missing_model_list(home):
    (home / "ZZMODEL.DIR").unlink()
    problems, _ = solve_checks("1", True, home, None)
    assert "Recreate models list" in problems[0]


def test_helper_left_running_by_stbatch_is_not_strap_open(monkeypatch):
    """Seen live: STBatch starts autolog.exe and leaves it running; that must not
    block the next solve."""
    import psutil

    folder = Path(r"C:\STRAPX")

    class P:
        def __init__(self, pid, name):
            self.info = {"pid": pid, "name": name, "exe": str(folder / name)}

    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [P(11, "autolog.exe")])
    monkeypatch.setattr(Path, "resolve", lambda self: self)
    assert running_strap_programs(folder) == []
    assert [r["name"] for r in running_strap_programs(folder, include_helpers=True)] == ["autolog.exe"]
    monkeypatch.setattr(psutil, "process_iter",
                        lambda attrs: [P(11, "autolog.exe"), P(12, "STRAP.exe")])
    assert [r["name"] for r in running_strap_programs(folder)] == ["STRAP.exe"]


def test_large_model_note_uses_strap_ini_nodesnoask(home):
    inst = home / "inst"
    inst.mkdir()
    (inst / "STRAP.INI").write_text("[MISC]\nx=1\n[SOLVER]\nNodesNoAsk=3\nSubNoAsk=3\n")
    (home / "GEOIN001.DAT").write_text("IGNORE\n/ JOINT COORDINATES\n1 0 0 0\n2 1 0 0\n"
                                       "3 2 0 0\n4 3 0 0\n")
    problems, actions = solve_checks("1", True, home, inst)
    assert problems == [] and "NodesNoAsk=3" in actions[0] and "about 4 nodes" in actions[0]
    (inst / "STRAP.INI").write_text("[SOLVER]\nNodesNoAsk=3000\n")
    assert solve_checks("1", True, home, inst) == ([], [])

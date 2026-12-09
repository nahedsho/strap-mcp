"""Phase F: verification kit and exports, against a FAKE STBatch.

No ATIR executable is run in the test suite. The fake mimics documented
behaviour: MODEL NEW creates the next model (GEOMnnn.DAT), SOLVE writes result
files, a malformed geometry line writes ERR1.LST and exits non-zero, REPORT
writes the named output file. ``tests/test_runner.py`` covers the GUI-program
behaviour (early return, background solver, message-box stall).
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

from strap_mcp import licence
from strap_mcp.verify import EXPORTS, export_run_file, kit_text, run_verification

TMP = Path(__file__).parent / "_tmp_phase_f"
FAST = {"settle_s": 0.5, "poll_s": 0.3, "idle_s": 30}

FAKE = r'''
import os, sys
from pathlib import Path
run = Path(sys.argv[1]); folder = run.parent
lines = [l.strip() for l in run.read_text().splitlines() if l.strip()]
model = None
total, axis = 0.0, 2
for l in lines:
    t = l.split()
    if t[0] == "MODEL":
        if t[1] == "NEW":
            nums = [int(p.stem[4:]) for p in folder.glob("GEOM*.DAT") if p.stem[4:].isdigit()]
            model = max(nums, default=0) + 1
            (folder / f"GEOM{model:03d}.DAT").write_bytes(b"geometry")
        elif t[1].isdigit():
            model = int(t[1])
    elif t[0] == "GEOM":
        if "ZZZ" in (folder / t[1]).read_text():
            (folder / "ERR1.LST").write_text("1  ZZZ 0 0\x04" + " " * 60 + "\n")
            sys.exit(3)
    elif t[0] == "LOADS" and len(t) > 1:
        for w in (folder / t[1]).read_text().splitlines():
            w = w.split()
            if w[:3] == ["UNIF", "GLOB", "FX2"]:      # 10 m beams, 'a TO b'
                total, axis = -float(w[3]) * 10 * (int(w[7]) - int(w[5]) + 1), 2
            elif w[:1] == ["FX3"]:
                total, axis = -float(w[1]), 3
    elif t[0] == "SOLVE":
        (folder / f"FORCE{model:03d}.DAT").write_bytes(b"f")
        (folder / f"RESLT{model:03d}.DAT").write_text(f"{total} {axis}")
    elif t[0] == "REPORT":
        reslt = folder / f"RESLT{model:03d}.DAT"     # reports read the solved results
        if reslt.exists():
            total, axis = float(reslt.read_text().split()[0]), int(reslt.read_text().split()[1])
        share = total / 2 * (0.5 if os.environ.get("FAKE_WRONG") else 1)
        cols = ["0"] * 6
        cols[axis - 1] = str(share)
        reac = "".join(f"{n} , 1 , " + " , ".join(cols) + "\n" for n in (1, 7))
        (folder / t[2]).write_text("NODES\n1 , 0 , 0 , 0\n2 , 0 , 3 , 0\n\nBEAMS\n1 , 1 , 2\n"
                                   "\nREACTIONS\n" + reac)
sys.exit(0)
'''


@pytest.fixture
def fake_install():
    TMP.mkdir(exist_ok=True)
    inst = TMP / "install"
    inst.mkdir()
    (inst / "fake_stbatch.py").write_text(FAKE)
    exe = inst / "STBatch.bat"
    exe.write_text(f'@"{sys.executable}" "%~dp0fake_stbatch.py" %*\r\n')
    for tpl, _ in EXPORTS.values():
        (inst / tpl).write_text("[REPORT]\n#_TITLE\n")
    yield inst, exe
    shutil.rmtree(TMP, ignore_errors=True)
    licence.clear()


def test_kit_files_are_packaged():
    assert kit_text("frame2d.geom").startswith("REPLACE")
    assert "ZZZ" in kit_text("bad.geom") and kit_text("add.geom").startswith("ADD")


def test_verification_matrix_default_skips_error_case(fake_install):
    _inst, exe = fake_install
    work = TMP / "work"
    work.mkdir()
    rep = run_verification(exe, work, timeout=60, **FAST)
    steps = {s["step"]: s for s in rep["steps"]}
    assert steps["b1"]["status"] == "completed" and steps["b1"]["ok"]
    assert steps["b1"]["new_models"] == [1] and steps["b1"]["result_files"] == ["FORCE001.DAT", "RESLT001.DAT"]
    assert steps["b1"]["parsed_sections"] == ["NODES", "BEAMS", "REACTIONS"]
    assert steps["b1"]["equilibrium"] == {"expected": 100.0, "reaction_sum": 100.0,
                                          "reaction_rows": 2, "ok": True}
    assert steps["b7"]["ok"] and steps["b7"]["equilibrium"]["ok"]
    assert "MODEL GRID" in kit_text("grid.geom")
    assert rep["answers"]["model_grid_accepted"] and rep["all_ok"]
    assert steps["b6"]["run_file"].splitlines()[0] == "MODEL 1" and steps["b6"]["ok"]
    assert "b3" not in steps                                       # message box -> opt-in
    assert rep["answers"]["model_new_number"] == 1 and rep["answers"]["b3_status"] == "not run"
    saved = json.loads((Path(rep["folder"]) / "verification_report.json").read_text())
    assert saved["answers"] == rep["answers"]
    assert all("*." not in s.get("run_file", "") for s in rep["steps"])   # never the dialog form


def test_verification_error_case_opt_in(fake_install):
    _inst, exe = fake_install
    work = TMP / "work3"
    work.mkdir()
    rep = run_verification(exe, work, timeout=60, include_error_case=True, **FAST)
    b3 = {s["step"]: s for s in rep["steps"]}["b3"]
    assert b3["status"] == "failed" and not b3["ok"] and b3["returncode"] == 3
    assert b3["error_files"] == {"ERR1.LST": "1  ZZZ 0 0"}       # padding/ removed
    assert rep["answers"]["error_file_names"] == ["ERR1.LST"]


def test_wrong_reactions_fail_verification(fake_install, monkeypatch):
    _inst, exe = fake_install
    monkeypatch.setenv("FAKE_WRONG", "1")
    work = TMP / "wrong"
    work.mkdir()
    rep = run_verification(exe, work, timeout=60, **FAST)
    steps = {s["step"]: s for s in rep["steps"]}
    assert steps["b1"]["ok"]                                  # files fine ...
    assert steps["b1"]["equilibrium"]["ok"] is False          # ... numbers not
    assert steps["b1"]["equilibrium"]["reaction_sum"] == 50.0
    assert rep["all_ok"] is False and rep["answers"]["model_grid_accepted"] is False


def test_kit_is_valid_for_a_space_model():
    """Laptop findings: 'A .. I ..' properties are rejected, a REPLACE file is a
    space model (bases must be fixed in all 6 DOF), ADD needs COORD 2."""
    geom = kit_text("frame2d.geom")
    assert " A " not in geom and "COMPUTE  RECT" in geom
    assert "X1  X2  X3  X4  X5  X6  1  7" in geom
    assert "COORD 2" in kit_text("add.geom")


def test_export_run_file(fake_install):
    inst, _ = fake_install
    out = TMP / "out"
    out.mkdir()
    run, name = export_run_file("staad", "3", inst, out)
    assert run.render().splitlines() == ["MODEL 3", "REPORT mcp_staad.rpt model_3.std", "END"]
    assert (out / "mcp_staad.rpt").exists() and name == "model_3.std"
    with pytest.raises(ValueError):
        export_run_file("ifc", "3", inst, out)
    with pytest.raises(ValueError):
        export_run_file("sdnf", "3", inst, out, output_name="my file.sdn")


server = pytest.importorskip("strap_mcp.server")


def test_tools_gated_by_licence(fake_install, monkeypatch):
    inst, exe = fake_install
    monkeypatch.setenv("STRAP_HOME", str(inst))
    monkeypatch.delenv("STRAP_MCP_LICENCE", raising=False)
    monkeypatch.delenv("STRAP_MCP_DRY_RUN", raising=False)
    monkeypatch.delenv("STRAP_MCP_READ_ONLY", raising=False)
    monkeypatch.setattr(server.Config, "_discover", lambda self: setattr(self, "stbatch_exe", exe))
    work = TMP / "w"
    r = server.strap_verify_install(model_dir=str(work))
    assert r["ok"] is False and r["licence_declaration_required"]
    r = server.strap_export("staad", "1", model_dir=str(work))
    assert r["ok"] is False and r.get("licence_declaration_required")
    licence.declare("trial")
    r = server.strap_verify_install(model_dir=str(work))
    assert r["ok"] and r["answers"]["model_new_number"] == 1 and r["answers"]["b1_ok"]
    r = server.strap_export("staad", "1", model_dir=str(work))
    assert r["status"] == "refused" and "GEOM001.DAT not found" in r["problems"][0]
    (work / "GEOM001.DAT").write_bytes(b"geometry")           # model 1 in this folder
    r = server.strap_export("staad", "1", model_dir=str(work))
    assert r["status"] == "completed" and r["output_exists"]
    assert r["output_file"].endswith("model_1.std")

"""Phase F: verification kit and exports, against a FAKE STBatch.

No ATIR executable is run in the test suite. The fake mimics the documented
behaviour: MODEL NEW adds a model to ZZMODEL.DIR, a malformed geometry line
writes ERR1.LST and exits non-zero, REPORT writes the named output file.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

from strap_mcp import licence
from strap_mcp.verify import EXPORTS, export_run_file, kit_text, run_verification

TMP = Path(__file__).parent / "_tmp_phase_f"

FAKE = r'''
import sys
from pathlib import Path
run = Path(sys.argv[1]); folder = run.parent
lines = [l.strip() for l in run.read_text().splitlines() if l.strip()]
zz = folder / "ZZMODEL.DIR"
def models():
    if not zz.exists():
        return bytearray(b"\x0e\x00HDR".ljust(100, b"\0") + b"".ljust(100, b" "))
    return bytearray(zz.read_bytes())
for l in lines:
    t = l.split()
    if t[0] == "MODEL" and t[1] == "NEW":
        d = models(); n = len(d) // 100 - 1
        flags = bytes(d[100:200]).rstrip(b" ") + b"1"
        d[100:200] = flags.ljust(100, b" ")
        d += " ".join(t[2:]).encode().ljust(78) + b"\x01\x00" + b" " * 20
        zz.write_bytes(bytes(d))
        (folder / f"GEOM{n:03d}.DAT").write_bytes(b"\x4b\x81\x9d\xff")
    elif t[0] == "GEOM":
        if "ZZZ" in (folder / t[1]).read_text():
            (folder / "ERR1.LST").write_text("ERROR line 3: bad coordinate ZZZ")
            sys.exit(3)
    elif t[0] == "REPORT":
        (folder / t[2]).write_text("NODES\n1 , 0 , 0 , 0\n2 , 0 , 3 , 0\n\nBEAMS\n1 , 1 , 2\n")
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


def test_verification_matrix_with_fake(fake_install):
    inst, exe = fake_install
    work = TMP / "work"
    work.mkdir()
    rep = run_verification(exe, work, timeout=60)
    steps = {s["step"]: s for s in rep["steps"]}
    assert steps["b1"]["ok"] and steps["b1"]["new_models"] == [1]
    assert steps["b1"]["parsed_sections"] == ["NODES", "BEAMS"]
    assert steps["b3"]["returncode"] == 3 and "ERR1.LST" in steps["b3"]["error_files"]
    assert steps["b6"]["run_file"].splitlines()[0] == "MODEL 1"
    assert rep["answers"]["model_new_number"] == 1
    assert rep["answers"]["error_file_names"] == ["ERR1.LST"]
    saved = json.loads((Path(rep["folder"]) / "verification_report.json").read_text())
    assert saved["answers"] == rep["answers"]
    assert all("*." not in s.get("run_file", "") for s in rep["steps"])   # never the dialog form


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
    assert r["ok"] and r["answers"]["model_new_number"] == 1
    r = server.strap_export("staad", "1", model_dir=str(work))
    assert r["output_exists"] and r["output_file"].endswith("model_1.std")

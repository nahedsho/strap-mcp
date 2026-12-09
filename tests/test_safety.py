"""Cross-cutting safety: read_only blocks every write; tools refuse licence files."""

import json
import shutil
import sys
from pathlib import Path

import pytest

server = pytest.importorskip("strap_mcp.server")
sys.path.insert(0, str(Path(__file__).parent))

TMP = Path(__file__).parent / "_tmp_safety"


@pytest.fixture
def folder(monkeypatch):
    TMP.mkdir(exist_ok=True)
    monkeypatch.setenv("STRAP_MCP_READ_ONLY", "1")
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def test_read_only_writes_nothing(folder):
    inputs = folder / "inputs"
    inputs.mkdir()
    ini = inputs / "colw.ini"
    ini.write_text("[PARAMETERS]\ncover=60\n")
    us = inputs / "usersect.dat"
    us.write_text("C\nEND\n")
    before = _files(folder)
    d = str(folder / "work")

    server.strap_render_geometry(joints=json.dumps([{"no": 1, "x": 0, "y": 0}]), model_dir=d)
    server.strap_render_loads(cases_json=json.dumps([{"title": "DL"}]), model_dir=d)
    server.strap_render_run_file(model="CURRENT", model_dir=d)
    server.strap_render_report(model_dir=d)
    assert server.strap_run("MODEL CURRENT\nEND\n", model_dir=d)["ok"] is False
    assert server.atir_ini_set("colw", "PARAMETERS", "cover", "40", ini_path=str(ini))["ok"] is False
    assert server.coldformed_add_shape("{}", usersect_path=str(us))["ok"] is False
    assert server.steel_table_write("[]", model_dir=d)["ok"] is False
    assert server.strap_verify_install(model_dir=d)["ok"] is False
    assert server.strap_export("staad", model_dir=d)["ok"] is False

    from dxf_fixtures import frame_plan
    pytest.importorskip("ezdxf")
    shutil.rmtree(folder / "dxf", ignore_errors=True)
    (folder / "dxf").mkdir()
    dxf = frame_plan(folder / "dxf" / "f.dxf")
    before |= {str(dxf.relative_to(folder))}
    r = server.autostrap_convert(str(dxf), json.dumps({"S-BEAM": "beam"}), model_dir=d)
    assert r["ok"] and "geometry_file" not in r

    assert _files(folder) == before, "read_only mode wrote files"
    assert ini.read_text() == "[PARAMETERS]\ncover=60\n"


@pytest.mark.parametrize("call", [
    lambda: server.strap_read_geoin(path=r"C:\ATIR\HF00000.HDN"),
    lambda: server.atir_ini_read(ini_path=r"C:\ATIR\DATT.DAT"),
    lambda: server.autostrap_read_drawing(r"C:\ATIR\atrlcc.dll"),
    lambda: server.steel_table_read(r"C:\ATIR\LOCKUPD.ATR"),
])
def test_licence_files_refused_everywhere(call):
    out = call()
    assert "off-limits" in json.dumps(out)

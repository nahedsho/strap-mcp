"""Model type: a REPLACE geometry is read as a SPACE model unless it says
``MODEL GRID`` (laptop finding: a slab rebuilt without it never solved)."""

import shutil
from pathlib import Path

import pytest

from strap_mcp.geoin import parse_geoin
from strap_mcp.geometry import GeometryFile, Joint

GUI_LOG = """IGNORE
/ Units M Ton
/ JOINT COORDINATES
COORD 2
1 0 0
2 5 0
; NEW SESSION
/ JOINT COORDINATES
COORD 2
MODEL GRID
; END OF COMMAND
"""


def test_geoin_reports_model_type():
    geo = parse_geoin(GUI_LOG)
    assert geo.model_type == "GRID" and geo.summary()["model_type"] == "GRID"
    assert "MODEL GRID" in geo.render()                  # kept when replaying the log
    assert parse_geoin("REPLACE\n/ JOINT COORDINATES\n1 0 0 0\n").model_type is None


def test_renderer_writes_model_line_after_coord():
    g = GeometryFile().add_joints([Joint(no=1, x=0, y=0)], coord2d=True, model_type="grid")
    assert g.render().splitlines()[1:5] == ["/ JOINT COORDINATES", "COORD 2", "MODEL GRID",
                                            "1  0  0"]
    with pytest.raises(ValueError):
        GeometryFile().add_joints([], model_type="GRID 2")


server = pytest.importorskip("strap_mcp.server")


def test_tool_warns_without_model_type():
    tmp_path = Path(__file__).parent / "_tmp_model_type"
    tmp_path.mkdir(exist_ok=True)
    try:
        _check_warnings(tmp_path)
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)


def _check_warnings(tmp_path: Path) -> None:
    log = tmp_path / "GEOIN001.DAT"
    log.write_text(GUI_LOG)
    r = server.strap_geoin_to_geometry(model=1, model_dir=str(tmp_path))
    assert r["ok"] and r["summary"]["model_type"] == "GRID" and "note" not in r
    text = (tmp_path / "geom_from_geoin.dat").read_text()
    assert text.startswith("REPLACE") and "MODEL GRID" in text and "/ Units M Ton" in text
    assert server.strap_geoin_to_geometry(model=1, model_dir=str(tmp_path),
                                          output_name="../x.dat")["ok"] is False
    # paging returns every line, header-only commands included, across pages
    seen, offset = [], 0
    while offset is not None:
        page = server.strap_read_geoin(path=str(log), include_lines=True, max_lines=2,
                                       offset=offset)
        for sec in page["sections"]:
            seen.append(sec["header"])
            seen.extend(sec["lines"])
        offset = page.get("next_offset")
    assert "/ Units M Ton" in seen and seen[-1] == "MODEL GRID"
    assert page["total_lines"] == 6                 # units slot + 3 + 2
    r = server.strap_render_geometry(joints=[{"no": 1, "x": 0, "y": 0}], coord2d=True,
                                     model_dir=str(tmp_path))
    assert "SPACE" in r["warnings"][0]
    r = server.strap_render_geometry(joints=[{"no": 1, "x": 0, "y": 0}], coord2d=True,
                                     model_type="GRID", model_dir=str(tmp_path))
    assert r["warnings"] == [] and "MODEL GRID" in r["text"]
    r = server.strap_render_geometry(joints=[{"no": 1, "x": 0, "y": 0}], model_type="PLANE",
                                     model_dir=str(tmp_path))
    assert "not verified" in r["warnings"][0]

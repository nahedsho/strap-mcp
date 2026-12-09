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


def test_replay_puts_model_type_in_first_joint_section():
    """Laptop: MODEL GRID right after the first COORD 2 is accepted (test5);
    before any header it is an ILLEGAL HEADER (test4)."""
    lines = parse_geoin(GUI_LOG).replay().splitlines()
    assert lines == ["REPLACE", "/ Units M Ton", "/ JOINT COORDINATES", "COORD 2",
                     "MODEL GRID", "1 0 0", "2 5 0"]
    plain = parse_geoin("IGNORE\n/ JOINT COORDINATES\n1 0 0 0\n").replay().splitlines()
    assert plain == ["REPLACE", "/ JOINT COORDINATES", "1 0 0 0"]


def test_solve_and_report_names_the_bad_field():
    folder = Path(__file__).parent / "_tmp_sar"
    folder.mkdir(exist_ok=True)
    try:
        r = server.strap_solve_and_report(title="t", joints=[{"no": 1, "x": 0, "yy": 1}],
                                          model_dir=str(folder))
        assert r["ok"] is False and r["stage"] == "geometry"
        assert "yy" in r["error"] and "Accepted fields" in r["error"]
        r = server.strap_solve_and_report(title="t", joints=[{"no": 1, "x": 0, "y": 0}],
                                          cases_json=[{"name": "no title"}],
                                          model_dir=str(folder))
        assert r["ok"] is False and r["stage"] == "loads" and "title" in r["error"]
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_stop_job_with_nothing_running():
    r = server.strap_stop_job()
    assert r["ok"] and r["stopped"] == []


def test_cros_property_lines_carry_units():
    """Local MCP test: the A/I2/I3 numbers are in the dimensions' unit (mm) and
    were returned without one - wrong by 1e6..1e12 in a model in metres."""
    import json
    import os

    home = os.environ.get("STRAP_CATALOG_DIR") or os.environ.get("STRAP_HOME")
    catalog = Path(home or ".") / "crosec.atr"
    if not home or not catalog.is_file():
        pytest.skip("set STRAP_CATALOG_DIR (or STRAP_HOME) to a folder with crosec.atr")
    r = server.cros_section_properties("I section", json.dumps(
        {"Bf": 150, "B": 7.1, "Tf": 10.7, "H": 300}), 5, str(catalog))
    assert r["strap_property_lines"][0] == "UNITS MM"
    assert r["strap_property_lines"][1].startswith("5  A  5188.06")
    r = server.cros_section_properties("I section", json.dumps(
        {"Bf": 15, "B": 0.71, "Tf": 1.07, "H": 30}), 5, str(catalog), units="cm")
    assert r["strap_property_lines"][0] == "UNITS CM"

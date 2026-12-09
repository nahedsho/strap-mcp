"""Tests for the geometry / loads / run-file / report builders."""

import pytest

from strap_mcp.geometry import (
    GeometryFile,
    Joint,
    Material,
    Property,
    Release,
    Restraint,
    joint_range,
)
from strap_mcp.loads import BeamLoad, Combination, JointLoad, LoadsFile
from strap_mcp.report import full_model_template
from strap_mcp.stbatch import ReportSpec, RunFile


def test_geometry_canonical_batch_headers():
    g = GeometryFile("REPLACE")
    g.add_joints([Joint(no=1, x=0, y=0)])
    g.add_restraints([Restraint(codes=["X1", "X2", "X6"], nodes=[1])])
    g.add_materials([Material(name="CONC")])
    g.add_property_groups(["1  1  TO  10"])
    g.add_properties([Property(no=1, kind="RECT", h2=0.3, h3=0.6)])
    g.add_releases([Release(ends=["MA", "MB"], members=["13 TO 18"])])

    text = g.render()
    # Canonical *batch-mode* headers (not the Command Mode dialect).
    assert "REPLACE" == text.splitlines()[0]
    assert "/ JOINT COORDINATES" in text
    assert "/ PROPERTY NUMBER" in text
    assert "/ MATERIAL" in text
    assert "/ PROPERTY DEFINITION" in text
    assert "/ BEAM END RELEASES" in text
    # The Command Mode dialect spellings must NOT appear as the canonical form.
    assert "/ PROPERTIES GROUPS" not in text
    assert "/ PROPERTIES TABLE" not in text
    assert "/ MATERIALS TABLE" not in text


def test_coord2d_emits_coord2_line():
    g = GeometryFile("REPLACE")
    g.add_joints([Joint(no=1, x=0, y=0)], coord2d=True)
    lines = g.render().splitlines()
    # COORD 2 must be the first line under / JOINT COORDINATES.
    idx = lines.index("/ JOINT COORDINATES")
    assert lines[idx + 1] == "COORD 2"


def test_user_material_value_line():
    g = GeometryFile("REPLACE")
    g.add_materials([Material(name="STEEL", e=20000000, pr=0.3)])
    text = g.render()
    assert "VALUE  STEEL  E  2e+07  PR  0.3" in text


def test_loads_combination_header_and_self_omits_magnitude():
    l = LoadsFile()
    case = l.add_case("SELF-WEIGHT AND ROOF LOADS")
    l.beam_loads(case, [BeamLoad(kind="SELF", direction="X3", members=["2 TO 16"])])
    l.combination(case, Combination(factors=[(1, 1.4), (3, 1.6)]))

    text = l.render()
    assert text.splitlines()[0] == "ASCII"
    assert "/ LOAD COMBINATIONS" in text
    # SELF weight must NOT carry a magnitude token.
    assert "SELF  X3  B  2 TO 16" in text
    assert "SELF  X3  0  B" not in text
    assert text.rstrip().endswith("/ END STATIC")


def test_run_file_dir_with_spaces_raises():
    run = RunFile(model="NEW", title="T", directory="C:/My Models", solve=True)
    with pytest.raises(ValueError, match="spaces"):
        run.render()


def test_run_file_render():
    run = RunFile(
        model="NEW", title="Plane frame", directory="D:/USER1",
        geom="G42.DAT", loads="L42.DAT", solve=True,
        reports=[ReportSpec("REPORT1.DAT", "out.csv")],
    )
    lines = run.render().splitlines()
    assert lines[0] == "MODEL NEW DIR D:/USER1 Plane frame"
    assert "SOLVE" in lines
    assert "REPORT REPORT1.DAT out.csv" in lines
    assert lines[-1] == "END"


def test_report_template_heading_before_every_block():
    body = full_model_template().render().splitlines()
    # Every data block must be preceded by a heading line so the parser never
    # merges sections. Spot-check the pairs.
    pairs = [
        ("NODES", "#LOOP NODES"),
        ("RESTRAINTS", "#LOOP RESTRAINTS"),
        ("MATERIALS", "#LOOP MATERIALS"),
        ("PROPERTIES", "#LOOP PROPERTIES"),
        ("LOADS", "#LOOP LOADS"),
        ("DEFLECTIONS", "#LOOP DEFLECTION"),
        ("BEAM RESULTS", "#LOOP BRESULTS NEEDS FORCES"),
        ("REACTIONS", "#LOOP REACTIONS"),
    ]
    for heading, loop in pairs:
        hi = body.index(heading)
        li = body.index(loop, hi)
        assert li == hi + 1, f"{heading} must be immediately before {loop}"


def test_coord2d_joints_have_two_coordinates():
    g = GeometryFile("REPLACE")
    g.add_joints([Joint(no=1, x=0, y=0, z=5)], coord2d=True)
    lines = g.render().splitlines()
    idx = lines.index("COORD 2")
    # Exactly x y — the z coordinate must be omitted in 2D.
    assert lines[idx + 1] == "1  0  0"


def test_joint_range_coord2d_omits_z():
    line = joint_range(1, 0, 0, 0, 6, 0, 15, 0, "EQ", coord2d=True)
    assert line == "1  0  0  TO  6  0  15  EQ"


def test_loads_last_case_terminator_is_end_static():
    l = LoadsFile()
    c1 = l.add_case("CASE 1")
    l.joint_loads(c1, [JointLoad(direction="FX2", magnitude=-1, nodes=[1])])
    c2 = l.add_case("CASE 2")
    l.joint_loads(c2, [JointLoad(direction="FX1", magnitude=1, nodes=[2])])

    text = l.render()
    lines = text.splitlines()
    assert lines[-1] == "/ END STATIC"
    # Only the intermediate case gets "/ END"; the last case does not repeat it.
    assert lines.count("/ END") == 1
    assert lines.count("/ END STATIC") == 1
    assert "/ END\n/ END STATIC" not in text


def test_empty_loads_file_raises():
    l = LoadsFile()
    with pytest.raises(ValueError, match="no load cases"):
        l.render()


def test_report_properties_uses_direct_parameters():
    text = full_model_template().render()
    # #PROP_DEF requires a [SECTIONS] block; the default template must not rely on it.
    assert "#PROP_DEF" not in text
    assert "#PROP_NO" in text
    assert "#PROP_A" in text
    assert "#PROP_I3" in text


def test_write_uses_crlf():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "g.geom"
        g = GeometryFile("REPLACE")
        g.add_joints([Joint(no=1, x=0, y=0)])
        g.write(p)
        data = p.read_bytes()
        assert b"\r\n" in data
        # Every newline is a CRLF — no bare LF (matches ATIR's Windows demo files).
        assert data.count(b"\n") == data.count(b"\r\n")

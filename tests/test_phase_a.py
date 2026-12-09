"""Phase A: geometry grammar extensions and the GEOIN reader.

Corpus tests run against ATIR's shipped demo models when ``STRAP_DEMO_DIR``
points at ``<install>\\demo``. ATIR's files are never committed to this repo.
"""

import os
from pathlib import Path

import pytest

from strap_mcp.geoin import canonical_header, parse_geoin, read_geoin
from strap_mcp.geometry import (
    Copy,
    GeometryFile,
    Joint,
    Member,
    Property,
    beta_line,
    copy_line,
    property_line,
)

DEMO = Path(os.environ["STRAP_DEMO_DIR"]) if os.environ.get("STRAP_DEMO_DIR") else None
needs_demo = pytest.mark.skipif(DEMO is None or not DEMO.is_dir(),
                                reason="set STRAP_DEMO_DIR to an ATIR demo folder")


# --- COMP sections (strcm.chm com_prop_comp_*) -------------------------------
def test_comp_i_matches_manual_example():
    p = Property(no=2, kind="COMP", shape="I",
                 dims={"H2": 0.6, "H3": 1.15, "T1": 0.12, "T2": 0.15, "L1": 0.28})
    assert " ".join(property_line(p).split()) == "2 COMP I H2 0.6 H3 1.15 T1 0.12 T2 0.15 L1 0.28"


def test_comp_dims_follow_manual_order_and_extras():
    p = Property(no=1, kind="COMP", shape="L", dims={"T1": 20, "H3": 50, "H2": 50},
                 sf2=0, sf3=0, mat=1)
    assert " ".join(property_line(p).split()) == "1 COMP L H2 50 H3 50 T1 20 SF2 0 SF3 0 MAT 1"


@pytest.mark.parametrize("kwargs, msg", [
    ({"shape": "HEX", "dims": {"H2": 1}}, "shape must be"),
    ({"shape": "PIPE", "dims": {"H2": 1}}, "requires"),
    ({"shape": "CIRC", "dims": {"H2": 1, "T1": 1}}, "does not take"),
    ({"shape": "RECT", "dims": {"H2": 1}, "rotate": True}, "ROTATE applies only"),
])
def test_comp_validation(kwargs, msg):
    with pytest.raises(ValueError, match=msg):
        property_line(Property(no=1, kind="COMP", **kwargs))


def test_rotate_appended_after_mat():
    p = Property(no=3, kind="COMP", shape="U", dims={"H2": 30, "T1": 1}, mat=2, rotate=True)
    assert property_line(p).split()[-3:] == ["MAT", "2", "ROTATE"]


# --- COPY / BETA ---------------------------------------------------------------
def test_copy_matches_manual_example():
    c = Copy(ref_node=1, to=(0.0, 0.0, -5.0), elem_inc=5, node_inc=4, nodes=["1 TO 4"])
    assert " ".join(copy_line(c).split()) == "COPY 1 TO 0 0 -5 ELEM 5 NODE 4 LIST 1 TO 4"


def test_copy_to_existing_node():
    c = Copy(ref_node=1, to_node=12, elem_inc=50, node_inc=10, nodes=["1 TO 8"])
    assert " ".join(copy_line(c).split()).startswith("COPY 1 TO N 12 ELEM 50")


def test_copy_needs_one_target():
    with pytest.raises(ValueError):
        copy_line(Copy(ref_node=1, elem_inc=1, node_inc=1, nodes=[1]))


def test_beta_line():
    assert " ".join(beta_line(270, [1, "5 TO 8"]).split()) == "BETA 270 1 5 TO 8"


def test_property_units_line_first():
    g = GeometryFile().add_properties([Property(no=1, kind="RECT", h2=50, h3=20)], units="cm")
    assert g.render().splitlines()[1:3] == ["/ PROPERTY DEFINITION", "UNITS  CM"]


# --- GEOIN reader ------------------------------------------------------------
_LOG = """ IGNORE
; NEW SESSION
/ WALLS
/ MEMBER INCIDENCES
/ JOINT COORDINATES
COORD 3
26  3.275  2.135  3. TO 28  19.075  2.135  3. EQ
1 0. 0. 0.
; END OF COMMAND
/ RESTRAINS
X1 X2 X3 X4 X5  1 TO 3
/ PROPERTIES TABLE
UNITS CM
1 COMP RECT H3 20. H2 50. MAT 1 SF2 0. SF3 0.
/ MEMBER RELEASES
MA MB  24 23 7 5 10
"""


def test_parse_log_structure():
    g = parse_geoin(_LOG)
    assert g.mode == "IGNORE"
    assert g.comments == 2
    s = g.summary()
    assert s["empty_headers"] == 2
    assert s["headers"] == {"JOINT COORDINATES": 1, "RESTRAINTS": 1,
                            "PROPERTIES TABLE": 1, "MEMBER RELEASES": 1}
    assert s["joint_lines"] == 2 and s["generated_joint_lines"] == 1


@pytest.mark.parametrize("raw, canon", [
    ("/ RESTRAINS", "RESTRAINTS"),
    ("/  PROPERTY   NUMBERS ", "PROPERTY NUMBER"),
    ("/ PROPERTY DEFINITION", "PROPERTIES TABLE"),
    ("/ BEAM END RELEASES", "MEMBER RELEASES"),
    ("/ COPY", "DUPLICATE A BLOCK"),
    ("/ WALLS", "WALLS"),
])
def test_canonical_headers(raw, canon):
    assert canonical_header(raw) == canon


def test_render_round_trip():
    g = parse_geoin(_LOG)
    again = parse_geoin(g.render())
    assert [(s.header, s.lines) for s in again.nonempty()] == \
           [(s.header, s.lines) for s in g.nonempty()]


def test_builder_output_parses_back():
    geom = (GeometryFile("REPLACE")
            .add_joints([Joint(no=1, x=0, y=0), Joint(no=2, x=5, y=0)])
            .add_members([Member(no=1, ja=1, jb=2)])
            .add_properties([Property(no=1, kind="COMP", shape="TUBE",
                                      dims={"H2": 0.2, "T1": 0.01})]))
    g = parse_geoin(geom.render())
    assert g.mode == "REPLACE"
    assert g.header_counts() == {"JOINT COORDINATES": 1, "MEMBER INCIDENCES": 1,
                                 "PROPERTIES TABLE": 1}


# --- demo corpus (optional) --------------------------------------------------
@needs_demo
def test_demo_logs_round_trip():
    files = sorted(DEMO.glob("geoin*.dat"))
    assert files
    for p in files:
        g = read_geoin(p)
        again = parse_geoin(g.render())
        assert [(s.header, s.lines) for s in again.nonempty()] == \
               [(s.header, s.lines) for s in g.nonempty()], p.name

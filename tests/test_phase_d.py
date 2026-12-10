"""Phase D: DXF/DWG geometry extraction and the DXF → STRAP converter.

Synthetic drawings come from ``dxf_fixtures`` (built with ezdxf). The user's own
drawings are exercised when ``STRAP_MCP_DXF_DIR`` points at a folder holding
``floor-plan-apartment.dxf`` (never committed).
"""

import json
import math
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
ezdxf = pytest.importorskip("ezdxf")

from dxf_fixtures import frame_plan, rotated_and_irregular_columns  # noqa: E402

import strap_mcp.dxf2strap as X  # noqa: E402
from strap_mcp.dxf2strap import Options, analyse, convert, pair_lines, suggest_roles  # noqa: E402
from strap_mcp.dxfgeom import (  # noqa: E402
    Affine,
    Drawing,
    _read_with_ezdxf,
    _read_with_tags,
    bulge_points,
    read_drawing,
)
from strap_mcp.geoin import parse_geoin  # noqa: E402

TMP = Path(__file__).parent / "_tmp_phase_d"
USER_DXF = os.environ.get("STRAP_MCP_DXF_DIR")
ROLES = {"S-BEAM": "beam", "S-COLS": "column", "A-DIMS": "ignore"}


@pytest.fixture(scope="module")
def tmp():
    TMP.mkdir(exist_ok=True)
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


@pytest.fixture(scope="module")
def frame(tmp):
    return frame_plan(tmp / "frame.dxf")


# --- geometry extraction -------------------------------------------------------
def test_backends_agree(frame):
    norm = lambda d: (
        sorted((l, round(x, 9), round(y, 9)) for l, ss in d.segments.items() for s in ss for x, y in s),
        sorted((l, round(c[0], 9), round(c[1], 9), round(r, 9)) for l, cs in d.circles.items() for c, r in cs),
        sorted((t.text, t.layer) for t in d.texts), d.insunits)
    assert norm(_read_with_ezdxf(frame)) == norm(_read_with_tags(frame))


def test_plain_floats_only(frame):
    d = read_drawing(frame)
    pts = [p for ss in d.segments.values() for s in ss for p in s]
    assert all(type(v) is float for p in pts for v in p)
    json.dumps(d.summary())


MINIMAL_R12 = """0
SECTION
2
HEADER
9
$INSUNITS
70
6
0
ENDSEC
0
SECTION
2
BLOCKS
0
BLOCK
2
COL
10
0
20
0
0
LWPOLYLINE
8
0
70
1
10
-0.2
20
-0.2
10
0.2
20
-0.2
10
0.2
20
0.2
10
-0.2
20
0.2
0
ENDBLK
0
ENDSEC
0
SECTION
2
ENTITIES
0
LWPOLYLINE
8
WALL
70
0
10
0
20
0
10
4
20
0
0
INSERT
8
COLUMNS
2
COL
10
5
20
5
41
2
42
2
50
90
0
ENDSEC
0
EOF
"""


def test_fallback_reader_handles_minimal_r12_and_blocks(tmp):
    path = tmp / "minimal.dxf"
    path.write_text(MINIMAL_R12)
    d = read_drawing(path)          # ezdxf rejects LWPOLYLINE without subclass markers
    assert d.backend == "builtin" and any("fallback" in w for w in d.warnings)
    assert d.insunits == 6 and d.segments["WALL"] == [((0.0, 0.0), (4.0, 0.0))]
    (poly,) = d.polygons["COLUMNS"]                     # block on layer 0 -> insert layer
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    assert math.isclose(min(xs), 4.6) and math.isclose(max(xs), 5.4)   # scale 2, rot 90
    assert math.isclose(min(ys), 4.6) and math.isclose(max(ys), 5.4)


def test_affine_compose():
    a = Affine.insert((10, 0), 2, 2, 90, (1, 0))
    assert all(math.isclose(u, v, abs_tol=1e-12) for u, v in zip(a((2, 0)), (10, 2)))
    b = Affine.insert((0, 5), 1, 1, 0, (0, 0)) @ a
    assert all(math.isclose(u, v, abs_tol=1e-12) for u, v in zip(b((2, 0)), (10, 7)))
    assert math.isclose(a.scale, 2) and math.isclose(a.rotation, 90)


def test_bulge_semicircle():
    pts = bulge_points((0, 0), (2, 0), 1.0)              # bulge 1 = half circle, CCW
    assert math.isclose(pts[-1][0], 2) and math.isclose(pts[-1][1], 0, abs_tol=1e-9)
    assert min(p[1] for p in pts) < -0.99                # CCW from (0,0) to (2,0) dips below
    assert all(math.isclose(math.dist(p, (1, 0)), 1) for p in pts)


def test_dwg_without_converter_is_explained(tmp, monkeypatch):
    from ezdxf.addons import odafc
    monkeypatch.setattr(odafc, "is_installed", lambda: False)
    path = tmp / "x.dwg"
    path.write_bytes(b"AC1018" + b"\0" * 64)
    with pytest.raises(RuntimeError, match="ODA File Converter"):
        read_drawing(path)


# --- role suggestion / options ---------------------------------------------------------
def test_suggest_roles():
    got = suggest_roles(["S-BEAM", "S-COLS", "A-WALL", "SLAB-EDGE", "A-DOOR", "A-DIMS", "X"])
    assert got == {"S-BEAM": "beam", "S-COLS": "column", "A-WALL": "wall",
                   "SLAB-EDGE": "contour", "A-DOOR": "ignore", "A-DIMS": "ignore", "X": "ignore"}


@pytest.mark.parametrize("kw", [
    {"roles": {"L": "slab"}}, {"roles": {}, "model": "3d"},
    {"roles": {}, "model": "space", "levels": [0.0]}, {"roles": {}, "units": "km"},
    {"roles": {}, "support": "roller"}, {"roles": {}, "drawing_scale": 0},
])
def test_options_validation(kw):
    with pytest.raises(ValueError):
        Options(**kw).validate()


# --- pairing --------------------------------------------------------------------
def test_pairing_basic_and_unpaired():
    segs = [((0, 0), (5, 0)), ((0, 0.3), (5, 0.3)), ((0, 3), (5, 3))]
    members, rest = pair_lines(segs, 0.1, 1.0, "beam", "L")
    (m,) = members
    assert math.isclose(m.width, 0.3) and m.a == (0.0, 0.15) and m.b == (5.0, 0.15)
    assert rest == [((0, 3), (5, 3))]


def test_pairing_long_face_against_split_faces():
    # outer face continuous; inner face interrupted at a junction
    segs = [((0, 0), (10, 0)), ((0, 0.25), (4, 0.25)), ((4.2, 0.25), (10, 0.25))]
    members, rest = pair_lines(segs, 0.1, 0.6, "wall", "L")
    assert len(members) == 2 and not rest


def test_binned_search_equals_brute_force(frame):
    d = read_drawing(Path(frame))
    o = Options(roles=ROLES)
    fast = analyse(d, o)
    orig = X._near_parallel_pairs
    X._near_parallel_pairs = lambda info, w, t: ((i, j) for i in range(len(info))
                                                  for j in range(i + 1, len(info)))
    try:
        slow = analyse(d, o)
    finally:
        X._near_parallel_pairs = orig
    key = lambda p: sorted((m.a, m.b, m.width) for m in p.members)
    assert key(fast) == key(slow)


# --- frame conversion --------------------------------------------------------------
def test_frame_analysis(frame):
    plan = analyse(read_drawing(frame), Options(roles=ROLES))
    beams = sorted(((round(m.a[0], 6), round(m.a[1], 6)), (round(m.b[0], 6), round(m.b[1], 6)))
                   for m in plan.members)
    assert len(beams) == 6
    assert ((0.0, 0.0), (12.0, 0.0)) in beams          # continuous line through a column
    assert ((0.0, 5.0), (6.0, 5.0)) in beams           # face-to-face, extended to centres
    assert all(math.isclose(m.width, 0.3) for m in plan.members)
    texted = [m for m in plan.members if m.depth_from_text]
    assert [(m.depth_from_text, m.depth) for m in texted] == [("30/60", pytest.approx(0.6))]
    assert sorted(c.shape for c in plan.columns) == ["circle"] + ["rect"] * 5


def test_frame_plane_model(frame):
    m = convert(read_drawing(frame), Options(roles=ROLES))
    r = m.report
    assert (r["nodes"], r["beam_members"], r["supports"]) == (6, 7, 6)
    g = parse_geoin(m.geometry)
    assert m.geometry.splitlines()[:2] == ["REPLACE", "/ UNITS KN M"]
    assert g.header_counts() == {"UNITS": 1, "MATERIAL": 1, "JOINT COORDINATES": 1,
                                 "PROPERTIES TABLE": 1,
                                 "PROPERTY NUMBER": 1, "MEMBER INCIDENCES": 1, "RESTRAINTS": 1}
    # plane = STRAP GRID: no BETA, H2 = width, H3 = depth (as STRAP writes GRID beams)
    assert g.model_type == "GRID"
    assert not any("ANGLE" in ln for ln in g.lines_for("MEMBER INCIDENCES"))
    assert "" not in m.geometry.splitlines()            # batch files allow no blank lines


def test_frame_space_model_and_loads(frame):
    m = convert(read_drawing(frame), Options(roles=ROLES, model="space", levels=[3.0, 6.0],
                                             dead_load=10, live_load=5))
    r = m.report
    assert (r["nodes"], r["beam_members"], r["column_members"], r["supports"]) == (18, 14, 12, 6)
    props = parse_geoin(m.geometry).lines_for("PROPERTIES TABLE")
    assert "COMP  CIRC  H2  0.5  MAT  1" in " ".join(props).replace("1  ", "", 0) or \
        any("CIRC" in p for p in props)
    assert m.loads and m.loads.count("DIST  GLOB  FX3  -10") == 1 and "-5" in m.loads
    # columns run from lower to upper node
    lines = m.geometry.splitlines()
    coords = {int(l.split()[0]): tuple(map(float, l.split()[1:4]))
              for l in lines[lines.index("/ JOINT COORDINATES") + 1:lines.index("/ PROPERTY DEFINITION")]}
    cols = [l.split() for l in parse_geoin(m.geometry).lines_for("MEMBER INCIDENCES")
            if not l.endswith("ANGLE 90")]
    assert len(cols) == 12
    assert all(coords[int(c[1])][2] < coords[int(c[2])][2] for c in cols)


def test_rotated_and_irregular_columns(tmp):
    path = rotated_and_irregular_columns(tmp / "cols.dxf")
    plan = analyse(read_drawing(path), Options(roles={"COLUMNS": "column"}))
    rect = next(c for c in plan.columns if c.shape == "rect")
    poly = next(c for c in plan.columns if c.shape == "polygon")
    assert rect.angle_deg == pytest.approx(30) and rect.dims == pytest.approx({"a": 0.6, "b": 0.3})
    assert poly.dims["area"] == pytest.approx(0.2) and poly.center == pytest.approx((0.22, 0.22))
    m = convert(read_drawing(path), Options(roles={"COLUMNS": "column"}, model="space",
                                            levels=[3.0]))
    text = m.geometry
    assert "COMPUTE  RECT  H2  0.3  H3  0.6" in text and "ANGLE  30" in text
    assert any(l.split()[1] == "A" and "I2" in l and "I3" in l
               for l in parse_geoin(text).lines_for("PROPERTIES TABLE"))


def test_scale_handling(tmp):
    path = frame_plan(tmp / "mm.dxf", units=4, scale=1000.0)       # same frame in mm
    plan = analyse(read_drawing(path), Options(roles=ROLES))
    assert len(plan.members) == 6 and not any("implausible" in w for w in plan.warnings)
    wrong = analyse(read_drawing(path), Options(roles=ROLES, units="m"))
    assert any("implausible" not in w for w in wrong.warnings) or wrong.members == []
    sheet = frame_plan(tmp / "sheet.dxf", units=4, scale=10.0)      # 1:100 sheet in mm
    plan = analyse(read_drawing(sheet), Options(roles=ROLES, drawing_scale=100))
    assert len(plan.members) == 6
    assert any("implausible" in w for w in analyse(read_drawing(sheet), Options(roles=ROLES)).warnings)


def test_mixed_layer_warning():
    d = Drawing(source="x", backend="t", insunits=6)
    for k in range(10):
        d.add_segment("ALL", (0, k * 3.0), (5, k * 3.0))
    d.add_segment("ALL", (0, 0.3), (5, 0.3))
    plan = analyse(d, Options(roles={"ALL": "wall"}))
    assert any("did not pair" in w for w in plan.warnings)


# --- server tools ---------------------------------------------------------------
server = pytest.importorskip("strap_mcp.server")


def test_tools(frame, tmp):
    r = server.autostrap_read_drawing(str(frame))
    assert r["suggested_roles"] == {"A-DIMS": "ignore", "S-BEAM": "beam", "S-COLS": "column"}
    r = server.autostrap_convert(str(frame), json.dumps(ROLES), model="space",
                                 levels_json="[3]", dead_load=12, model_dir=str(tmp / "out"))
    assert r["ok"] and Path(r["geometry_file"]).exists() and Path(r["loads_file"]).exists()
    assert r["report"]["column_members"] == 6
    bad = server.autostrap_convert(str(frame), json.dumps({"S-BEAM": "slab"}))
    assert bad["ok"] is False


# --- user's drawings (optional) --------------------------------------------------------
@pytest.mark.skipif(not USER_DXF, reason="set STRAP_MCP_DXF_DIR")
def test_user_apartment_walls():
    path = Path(USER_DXF) / "floor-plan-apartment.dxf"
    d = read_drawing(path)
    assert any("implausible" in w for w in analyse(d, Options(roles={"A-WALL": "wall"})).warnings)
    plan = analyse(d, Options(roles={"A-WALL": "wall"}, units="m"))
    assert len(plan.members) == 7 and sorted({round(m.width, 3) for m in plan.members}) == [0.2, 0.25]
    m = convert(d, Options(roles={"A-WALL": "wall"}, units="m"))
    # plane: walls are supports only where beams/slab meet them (no isolated support nodes)
    assert m.report["nodes"] == 0 and any("walls become supports" in w
                                          for w in m.report["warnings"])
    m = convert(d, Options(roles={"A-WALL": "wall"}, units="m", model="space", levels=[3.0]))
    assert m.report["wall_elements"] == 204

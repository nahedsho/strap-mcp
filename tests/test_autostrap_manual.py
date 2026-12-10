"""DXF -> STRAP conversion against the AutoSTRAP 2019 manual.

Plane model = STRAP GRID written the way STRAP writes the user's own GRID model
(COORD 2 / MODEL GRID, "COMP RECT H3 <depth> H2 <width>", pinned "X1 X2 X3",
QUAD nodes (x0,y0) (x1,y0) (x0,y1) (x1,y1)); slab meshes in "spaces";
openings enclosed by contours; edge columns connected to the slab-edge node;
BEAMD continuous beams and end-support rules.
"""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from strap_mcp.dxf2strap import Options, build_model, convert  # noqa: E402
from strap_mcp.dxfgeom import Drawing  # noqa: E402
from strap_mcp.geoin import parse_geoin  # noqa: E402


def beam(d: Drawing, a, b, w=0.3, layer="B"):
    """A beam drawn by its two face lines."""
    (x0, y0), (x1, y1) = a, b
    L = math.dist(a, b)
    nx, ny = -(y1 - y0) / L * w / 2, (x1 - x0) / L * w / 2
    d.add_segment(layer, (x0 + nx, y0 + ny), (x1 + nx, y1 + ny))
    d.add_segment(layer, (x0 - nx, y0 - ny), (x1 - nx, y1 - ny))


def box(d: Drawing, cx, cy, s=0.4, layer="C"):
    r = s / 2
    d.add_path(layer, [(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r)],
               closed=True)


def rect(d: Drawing, x0, y0, x1, y1, layer="S"):
    d.add_path(layer, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], closed=True)


ROLES = {"B": "beam", "C": "column", "S": "contour", "W": "wall"}


def bay_frame() -> Drawing:
    """Two 6 x 5 bays framed by beams, columns at the beam junctions."""
    d = Drawing(source="t", backend="t", insunits=6)
    for y in (0, 5):
        beam(d, (0, y), (12, y))
    for x in (0, 6, 12):
        beam(d, (x, 0), (x, 5))
    for x in (0, 6, 12):
        for y in (0, 5):
            box(d, x, y)
    return d


def quads(geometry: str):
    g = parse_geoin(geometry)
    lines = geometry.splitlines()
    start = lines.index("/ JOINT COORDINATES")
    xy = {}
    for ln in lines[start + 1:]:
        if ln.startswith("/"):
            break
        p = ln.split()
        if p[0].isdigit():
            xy[int(p[0])] = (float(p[1]), float(p[2]))
    inc = [ln for ln in g.lines_for("MEMBER INCIDENCES") if ln != "BEAM"]
    k = inc.index("QUAD") if "QUAD" in inc else len(inc)
    beams = [list(map(int, ln.split()[:3])) for ln in inc[:k]]
    qs = [list(map(int, ln.split()[:5])) for ln in inc[k + 1:]]
    return xy, beams, qs


def area(xy, q):
    (x0, y0), (x1, _), (_, y1) = xy[q[1]], xy[q[2]], xy[q[3]]
    return abs(x1 - x0) * abs(y1 - y0)


def test_plane_is_strap_grid():
    m = convert(bay_frame(), Options(roles=ROLES))
    lines = m.geometry.splitlines()
    i = lines.index("/ JOINT COORDINATES")
    assert lines[i + 1:i + 3] == ["COORD 2", "MODEL GRID"]       # placement proven live
    assert parse_geoin(m.geometry).model_type == "GRID"
    assert len(lines[i + 3].split()) == 3                          # n x y
    assert "1  COMPUTE  RECT  H2  0.3  H3  0.5  MAT  1" in lines    # H2 width, H3 depth
    assert not any("ANGLE" in ln for ln in lines)
    assert "X1  X2  X3  1 TO 6" in lines                            # pinned like STRAP's GRID
    assert m.report["model_type"] == "GRID" and m.report["support_type"] == "pinned"
    fixed = convert(bay_frame(), Options(roles=ROLES, support="fixed"))
    assert "X1  X2  X3  X4  X5  X6  1 TO 6" in fixed.geometry.splitlines()


def test_space_model_keeps_space_conventions():
    m = convert(bay_frame(), Options(roles=ROLES, model="space", levels=[3.0]))
    assert "MODEL" not in m.geometry and m.report["support_type"] == "fixed"
    assert "ANGLE  90" in m.geometry


def test_slab_mesh_conforms_to_beams_and_loads():
    m = convert(bay_frame(), Options(roles=ROLES, slab_thickness=0.2, slab_dead=5,
                                     slab_live=2, dead_load=3))
    xy, beams, qs = quads(m.geometry)
    assert m.report["slab_elements"] == len(qs) == 60
    assert m.report["slab"]["spaces"] == 2
    assert sum(area(xy, q) for q in qs) == pytest.approx(60.0)
    for q in qs:                      # STRAP order: (x0,y0) (x1,y0) (x0,y1) (x1,y1)
        a, b, c, d = (xy[n] for n in q[1:])
        assert a[1] == b[1] and c[1] == d[1] and a[0] == c[0] and b[0] == d[0]
        assert b[0] > a[0] and c[1] > a[1]
    beam_nodes = {n for b in beams for n in b[1:]}
    edge = {n for q in qs for n in q[1:]
            if xy[n][0] in (0, 6, 12) or xy[n][1] in (0, 5)}
    assert edge <= beam_nodes          # every slab node on a beam line is a beam node
    assert "TH  0.2  MAT  1" in m.geometry
    assert m.loads.splitlines() == [
        "ASCII", "DEAD", "/ BEAM LOADS", "DIST  GLOB  FX3  -3  B  1 TO 39",
        "/ PRESSURE", "FX3P  GL  -5  EL  40 TO 99", "/ END",
        "LIVE", "/ PRESSURE", "FX3P  GL  -2  EL  40 TO 99", "/ END STATIC"]


def test_contour_cantilever_opening_and_edge_column():
    d = Drawing(source="t", backend="t", insunits=6)
    for y in (0, 5):
        beam(d, (0, y), (6, y))
    for x in (0, 6):
        beam(d, (x, 0), (x, 5))
    for x, y in ((0, 0), (6, 0), (0, 5), (6, 5)):
        box(d, x, y)
    box(d, 7.8, 4.8)                       # corner column, faces flush with the slab edge
    d.add_path("S", [(6, 0), (8, 0), (8, 5), (6, 5)], closed=False)   # cantilever outline
    rect(d, 2, 2, 3, 3)                    # opening inside the bay
    m = convert(d, Options(roles=ROLES, slab_thickness=0.2))
    xy, beams, qs = quads(m.geometry)
    assert sum(area(xy, q) for q in qs) == pytest.approx(30 - 1 + 10)
    assert m.report["slab"]["openings"] == 1 and m.report["slab"]["spaces"] == 2
    r = m.report
    assert r["supports"] == 5 and r["columns_connected_off_centre"] == 1
    assert r["max_column_offset_m"] == pytest.approx(math.hypot(0.2, 0.2), abs=1e-3)
    corner = [n for n, p in xy.items() if p == (8.0, 5.0)]
    assert corner and str(corner[0]) in m.geometry.splitlines()[-1].split()


def test_gaps_under_2cm_are_closed():
    d = bay_frame()
    d.add_path("S", [(12.015, 0), (14, 0), (14, 5), (12.015, 5)], closed=False)
    m = convert(d, Options(roles=ROLES, slab_thickness=0.2))
    xy, _, qs = quads(m.geometry)
    assert sum(area(xy, q) for q in qs) == pytest.approx(60 + 2 * 5, abs=0.2)
    assert m.report["slab"]["spaces"] == 3


def test_skew_plan_is_reported_not_guessed():
    d = bay_frame()
    beam(d, (0, 0), (6, 5))
    m = convert(d, Options(roles=ROLES, slab_thickness=0.2))
    assert m.report["slab_elements"] == 0
    assert any("not parallel or perpendicular" in w for w in m.report["warnings"])
    rot = Drawing(source="t", backend="t", insunits=6)       # whole plan at 30 deg
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    R = lambda p: (p[0] * c - p[1] * s, p[0] * s + p[1] * c)
    for a, b in (((0, 0), (6, 0)), ((0, 5), (6, 5)), ((0, 0), (0, 5)), ((6, 0), (6, 5))):
        beam(rot, R(a), R(b))
    m = convert(rot, Options(roles=ROLES, slab_thickness=0.2, slab_mesh_angle=30))
    xy, _, qs = quads(m.geometry)
    assert m.report["slab_elements"] == 30


def test_plane_walls_support_only_connected_nodes():
    d = Drawing(source="t", backend="t", insunits=6)
    beam(d, (0, 0), (6, 0))
    beam(d, (0, 5), (6, 5))
    beam(d, (0, 0), (0, 5), layer="W", w=0.2)
    beam(d, (6, 0), (6, 5), layer="W", w=0.2)
    m = convert(d, Options(roles=ROLES, slab_thickness=0.2))
    xy, beams, qs = quads(m.geometry)
    sup = m.geometry.splitlines()[-1]
    wall_nodes = sorted(n for n, p in xy.items() if p[0] in (0.0, 6.0))
    assert len(wall_nodes) == 12 and m.report["supports"] == 12
    bare = convert(d, Options(roles=ROLES))
    assert bare.report["supports"] == 4               # only beam ends meet the walls


def test_beamd_continuity_and_support_rules():
    d = Drawing(source="t", backend="t", insunits=6)
    beam(d, (0, 0), (5, 0))
    beam(d, (5, 0), (10, 1.5))                 # ~17 deg kink -> same continuous beam
    beam(d, (10, 1.5), (10, 6))                # 90 deg -> separate beam
    beam(d, (-3, 0), (0, 0), layer="W", w=0.2)   # wall in line with B1 -> fixed
    beam(d, (8.5, 6), (11.5, 6), layer="W", w=0.2)   # wall across the beam end -> pinned
    box(d, 5, 0)
    box(d, 10, 1.5)
    plan_d = convert(d, Options(roles=ROLES))
    bd = plan_d.report["beamd"]["beams"]
    long = next(b for b in bd if b["length_m"] > 9)
    assert long["length_m"] == pytest.approx(5 + math.hypot(5, 1.5), abs=1e-3)
    ends = {s["at_m"]: s for s in long["supports"]}
    assert ends[0.0]["by"] == "wall" and ends[0.0]["end_condition"] == "fixed"
    assert [s["by"] for s in long["supports"]] == ["wall", "column", "column"]
    other = next(b for b in bd if b is not long)
    assert other["supports"][0]["by"] == "column"
    assert other["supports"][-1]["by"] == "wall"
    assert other["supports"][-1]["end_condition"] == "pinned"


def test_server_writes_beamd_file(tmp_path_factory=None):
    server = pytest.importorskip("strap_mcp.server")
    ezdxf = pytest.importorskip("ezdxf")
    from dxf_fixtures import frame_plan
    import json
    import shutil
    tmp = Path(__file__).parent / "_tmp_manual"
    tmp.mkdir(exist_ok=True)
    try:
        f = frame_plan(tmp / "f.dxf")
        r = server.autostrap_convert(str(f), json.dumps({"S-BEAM": "beam", "S-COLS": "column"}),
                                     slab_thickness=0.2, slab_dead=4, model_dir=str(tmp / "out"))
        assert r["ok"], r
        assert Path(r["beamd_file"]).is_file() and Path(r["loads_file"]).is_file()
        assert r["report"]["slab_elements"] == 60
        bad = server.autostrap_convert(str(f), json.dumps({"S-BEAM": "beam"}), slab_dead=4)
        assert bad["ok"] is False and "slab_thickness" in bad["error"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- lines in the strcm.chm syntax (live check on a licensed install pending) -------
def test_builders_write_the_probe_lines():
    from strap_mcp.geometry import Element, GeometryFile, Member
    from strap_mcp.loads import BeamLoad, GlobalLoad, JointLoad, LoadsFile
    g = GeometryFile().add_members([Member(no=1, ja=1, jb=2)],
                                   [Element(no=6, nodes=[1, 2, 4, 5]),
                                    Element(no=7, nodes=[2, 3, 5])])
    assert g.render().splitlines()[1:] == ["/ MEMBER INCIDENCES", "BEAM", "1  1  2", "QUAD",
                                           "6  1  2  4  5", "TRIANGLE", "7  2  3  5"]
    lf = LoadsFile()
    c = lf.add_case("PROBE")
    lf.beam_loads(c, [BeamLoad(kind="P", global_axis=True, values=[-2.0], positions=[1.5],
                               members=[1]),
                      BeamLoad(kind="DIST", global_axis=True, values=[-1.0, -2.0],
                               positions=[1.0, 2.0], members=[2])])
    lf.joint_loads(c, [JointLoad(direction="FX3", magnitude=-3.0, nodes=[5])])
    lf.global_loads(c, [GlobalLoad(magnitude=-0.3, corners=[[0, 0], [8, 0], [0, 4]])])
    norm = lambda ln: " ".join(ln.split())
    got = [norm(ln) for ln in lf.render().splitlines()]
    for probe in ("P GLOB FX3 -2 XP 1.5 B 1", "DIST GLOB FX3 -1 -2 XP 1 2 B 2",
                  "FX3 -3 N 5", "GLOB X3", "DIST -0.3 COORD 0 0 P 8 0 P 0 4 BEAM"):
        assert probe in got
    with pytest.raises(ValueError):
        GeometryFile().add_members([], [Element(no=1, nodes=[1, 2])])


def test_slab_loads_to_beams_by_strap_global_loads():
    m = convert(bay_frame(), Options(roles=ROLES, slab_dead=5, slab_live=2,
                                     slab_load_to="beams"))
    assert m.report["slab_elements"] == 0 and m.report["slab_area_loads"] == 2
    lines = m.loads.splitlines()
    assert lines.count("GLOB  X3") == 2
    areas = [ln.split() for ln in lines if ln.startswith("DIST  -5  COORD")]
    total = 0.0
    for a in areas:
        x1, y1, x2, y2, x3, y3 = map(float, (a[3], a[4], a[6], a[7], a[9], a[10]))
        total += abs((x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1))
        assert a[-1] == "BEAM"
    assert total == pytest.approx(60.0)
    # the opening is not loaded: cantilever drawing from above
    d = Drawing(source="t", backend="t", insunits=6)
    for y in (0, 5):
        beam(d, (0, y), (6, y))
    for x in (0, 6):
        beam(d, (x, 0), (x, 5))
    rect(d, 2, 2, 3, 3)
    m = convert(d, Options(roles=ROLES, slab_dead=1, slab_load_to="beams"))
    areas = [ln.split() for ln in m.loads.splitlines() if ln.startswith("DIST  -1  COORD")]
    total = sum(abs((float(a[6]) - float(a[3])) * (float(a[10]) - float(a[4]))) for a in areas)
    assert total == pytest.approx(29.0)


def test_point_loads_on_beam_and_node():
    m = convert(bay_frame(), Options(roles=ROLES, point_loads=[
        {"x": 2.5, "y": 0, "dead": 20, "live": 5},       # mid-span of a beam
        {"x": 6, "y": 5, "dead": 10},                    # at a node
        {"x": 3, "y": 2.5, "dead": 1}]))                 # in the air: no slab
    r = m.report
    assert r["point_loads"] == {"on_beams": 2, "at_nodes": 1, "not_applied": 1}
    norm = [" ".join(ln.split()) for ln in m.loads.splitlines()]
    assert any(ln.startswith("P GLOB FX3 -20 XP 2.5 B ") for ln in norm)
    assert any(ln.startswith("FX3 -10 N ") for ln in norm)
    # with a slab mesh the point gets its own node -> joint load
    m = convert(bay_frame(), Options(roles=ROLES, slab_thickness=0.2,
                                     point_loads=[{"x": 3.3, "y": 2.2, "dead": 1}]))
    assert m.report["point_loads"]["at_nodes"] == 1


def test_flanged_beams_from_three_and_four_lines():
    d = Drawing(source="t", backend="t", insunits=6)
    beam(d, (0, 0), (6, 0), w=0.2)
    d.add_segment("B", (0, 0.1 + 0.5), (6, 0.1 + 0.5))        # one flange line -> L
    beam(d, (0, 5), (6, 5), w=0.2)
    d.add_segment("B", (0, 5.4), (6, 5.4))                    # two flange lines -> T
    d.add_segment("B", (0, 4.6), (6, 4.6))
    for x, y in ((0, 0), (6, 0), (0, 5), (6, 5)):
        box(d, x, y, 0.2)
    m = convert(d, Options(roles=ROLES, flanged_beams=True, flange_thickness=0.12,
                           beam_depth=0.6))
    props = [" ".join(ln.split()[1:]) for ln in m.geometry.splitlines() if "COMP" in ln]
    assert sorted(props) == ["COMP L H2 0.7 H3 0.6 T1 0.2 T2 0.12 MAT 1",   # 0.2 web + 0.5
                             "COMP T H2 0.8 H3 0.6 T1 0.2 T2 0.12 MAT 1"]   # 0.3 + 0.2 + 0.3
    assert m.report["detected"]["beams"] == 2          # flange lines are not extra beams
    assert sorted(f["shape"] for f in m.report["flanged_beams"]) == ["L", "T"]
    plain = convert(d, Options(roles=ROLES, beam_depth=0.6))
    assert "COMP  T" not in plain.geometry and not plain.report["flanged_beams"]

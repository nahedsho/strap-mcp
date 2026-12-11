"""One drawing per floor (space models): each floor's beams and slabs from its own
drawing; the columns and walls between a level and the level below from the
upper level's drawing, standing on the floor below."""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_autostrap_manual import ROLES, bay_frame, beam, box, quads  # noqa: E402
from strap_mcp.dxf2strap import Options, analyse, build_model, convert  # noqa: E402
from strap_mcp.dxfgeom import Drawing  # noqa: E402


def joints(geometry: str) -> dict[int, tuple[float, float, float]]:
    lines = geometry.splitlines()
    out = {}
    for ln in lines[lines.index("/ JOINT COORDINATES") + 1:]:
        if ln.startswith("/"):
            break
        p = ln.split()
        if p[0].isdigit():
            out[int(p[0])] = tuple(float(v) for v in p[1:4])
    return out


def members(geometry: str) -> list[tuple[int, int, int]]:
    _, beams, _ = quads(geometry)
    return [tuple(b) for b in beams]


def upper_floor(extra_col=(3, 0), wall=False) -> Drawing:
    """One 6 x 5 bay (the left bay of bay_frame) and a column standing mid-span on
    the lower y=0 beam; optionally a wall along y=0 instead of the beam."""
    d = Drawing(source="t", backend="t", insunits=6)
    if not wall:
        beam(d, (0, 0), (6, 0))
    beam(d, (0, 5), (6, 5))
    for x in (0, 6):
        beam(d, (x, 0), (x, 5))
    for x, y in ((0, 0), (6, 0), (0, 5), (6, 5)):
        box(d, x, y)
    if extra_col:
        box(d, *extra_col)
    if wall:
        beam(d, (0, 0), (6, 0), w=0.2, layer="W")
    return d


def opts(**kw) -> Options:
    return Options(roles=ROLES, model="space", levels=[3.0, 6.0], **kw)


def test_same_drawing_for_every_level_is_the_single_drawing_model():
    o = opts(slab_thickness=0.2, slab_dead=5)
    one = convert(bay_frame(), o)
    p = analyse(bay_frame(), o)
    per = build_model({3.0: p, 6: p}, opts(slab_thickness=0.2, slab_dead=5))
    assert per.geometry == one.geometry and per.loads == one.loads
    assert "drawings" not in per.report


def test_upper_column_stands_on_lower_beam_mid_span():
    o = opts()
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor(), o)}, o)
    r = m.report
    assert r["drawings"] == 2
    assert r["column_members"] == 6 + 5
    assert r["beam_members"] == (7 + 1) + (4 + 1)   # y=0 beams split at x=3 on both floors
    xyz = joints(m.geometry)
    at = {v: k for k, v in xyz.items()}
    n_bot = at[(3.0, 0.0, 3.0)]
    ms = members(m.geometry)
    assert any({a, b} == {n_bot, at[(3.0, 0.0, 6.0)]} for _, a, b in ms)   # the column
    assert sum(1 for _, a, b in ms if n_bot in (a, b)) == 3                # + 2 beam halves
    assert not [w for w in r["warnings"] if "stand on no" in w]
    assert max(z for _, _, z in xyz.values()) == 6.0
    assert not any(x > 6 for x, _, z in xyz.values() if z == 6.0)          # level 6: one bay


def test_floating_upper_column_is_reported_unless_the_slab_carries_it():
    o = opts()
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor((3, 2.5)), o)}, o)
    assert any("1 column(s) of an upper drawing stand on no" in w and "(3.00, 2.50) at 3"
               in w for w in m.report["warnings"])
    o = opts(slab_thickness=0.2)
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor((3, 2.5)), o)}, o)
    assert not [w for w in m.report["warnings"] if "stand on no" in w]
    assert (3.0, 2.5, 3.0) in joints(m.geometry).values()                  # a slab node


def test_upper_wall_stands_on_lower_beam():
    o = opts(wall_element_size=1.0)
    m = build_model({3.0: analyse(bay_frame(), o),
                     6.0: analyse(upper_floor(None, wall=True), o)}, o)
    r = m.report
    assert r["wall_elements"] == 6 * 3                     # 6 m x 3 m, 1 m elements
    assert not [w for w in r["warnings"] if "stand on no" in w]
    xyz = joints(m.geometry)
    for x in range(7):                                     # lower beam split at every wall node
        assert (float(x), 0.0, 3.0) in xyz.values()
    assert r["beam_members"] == (7 + 5) + 3                # y=0 lower beam: 6 pieces in bay 1


def test_slab_loads_to_beams_use_each_floors_spaces():
    o = opts(slab_dead=5, slab_load_to="beams")
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor(None), o)}, o)
    blocks = m.loads.split("GLOB  X3  LEVEL  ")
    by_level = {b.split()[0]: b.count("BEAM") for b in blocks[1:]}
    assert by_level == {"3": 2, "6": 1}
    assert m.report["slab_area_loads"] == 3


def test_point_load_goes_to_its_floors_drawing():
    o = opts(point_loads=[{"x": 9, "y": 0, "dead": 10, "z": 3}, {"x": 9, "y": 0, "dead": 10}])
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor(None), o)}, o)
    assert m.report["point_loads"] == {"on_beams": 1, "at_nodes": 0, "not_applied": 1}


def test_beamd_lines_per_drawing():
    o = opts()
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor(), o)}, o)
    bd = m.report["beamd"]
    names = [b["name"] for b in bd["beams"]]
    assert any(n.startswith("L3-") for n in names) and any(n.startswith("L6-") for n in names)
    for b in bd["beams"]:
        assert set(b["members"]) <= {f"{z:g}" for z in b["levels"]}
    upper = [c for c in bd["columns"] if c["name"].startswith("L6-")]
    lower = [c for c in bd["columns"] if c["name"].startswith("L3-")]
    assert upper and all(c["support_node"] is None for c in upper)
    assert lower and all(c["support_node"] for c in lower)
    assert isinstance(m.report["detected"], list) and len(m.report["detected"]) == 2


def test_bad_level_mappings_are_refused():
    o = opts()
    with pytest.raises(ValueError, match="levels"):
        build_model({3.0: analyse(bay_frame(), o)}, o)
    p = Options(roles=ROLES)
    with pytest.raises(ValueError, match="space"):
        build_model({0.0: analyse(bay_frame(), p), 1.0: analyse(upper_floor(), p)}, p)


def test_three_drawings_settle():
    o = Options(roles=ROLES, model="space", levels=[3.0, 6.0, 9.0], slab_thickness=0.2)
    top = upper_floor((4, 2), wall=True)
    m = build_model({3.0: analyse(bay_frame(), o), 6.0: analyse(upper_floor((2, 2.5)), o),
                     9.0: analyse(top, o)}, o)
    assert not [w for w in m.report["warnings"] if "stand on no" in w or "settle" in w]
    assert m.report["drawings"] == 3
    assert math.isclose(max(z for _, _, z in joints(m.geometry).values()), 9.0)


def test_two_copies_of_one_drawing_give_the_single_drawing_geometry():
    o = opts(slab_thickness=0.2, slab_dead=5, wall_element_size=1.0)
    one = convert(upper_floor(None, wall=True), o)
    two = build_model({3.0: analyse(upper_floor(None, wall=True), o),
                       6.0: analyse(upper_floor(None, wall=True), o)}, o)
    assert two.report["drawings"] == 2
    assert two.geometry == one.geometry and two.loads == one.loads


def test_server_floor_drawings():
    server = pytest.importorskip("strap_mcp.server")
    pytest.importorskip("ezdxf")
    from dxf_fixtures import frame_plan
    import json
    import shutil
    tmp = Path(__file__).parent / "_tmp_floors"
    tmp.mkdir(exist_ok=True)
    try:
        f1, f2 = frame_plan(tmp / "f1.dxf"), frame_plan(tmp / "f2.dxf")
        roles = json.dumps({"S-BEAM": "beam", "S-COLS": "column"})
        kw = dict(model="space", levels_json="[3, 6, 9]", model_dir=str(tmp / "out"))
        one = server.autostrap_convert(str(f1), roles, **kw)
        r = server.autostrap_convert(str(f1), roles, floor_drawings_json=json.dumps(
            [{"z": 6, "path": str(f2)}]), **kw)
        assert r["ok"], r
        assert r["report"]["drawings"] == 2
        assert r["report"]["floor_drawings"] == {"3": str(f1), "6": str(f2), "9": str(f1)}
        assert r["report"]["nodes"] == one["report"]["nodes"]
        bad = server.autostrap_convert(str(f1), roles, floor_drawings_json=json.dumps(
            [{"z": 4, "path": str(f2)}]), **kw)
        assert bad["ok"] is False and "[4.0]" in bad["error"]
        bad = server.autostrap_convert(str(f1), roles, floor_drawings_json=json.dumps(
            [{"z": 0}]), **dict(kw, model="plane"))
        assert bad["ok"] is False and "space" in bad["error"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

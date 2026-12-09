"""Phase C: CroSec catalog + section properties, steel-table ASCII, USERSECT.DAT.

Unit tests use small synthetic files. Corpus tests (``STRAP_DEMO_DIR``) check the
real install files without modifying them.
"""

import json
import math
import os
import shutil
from pathlib import Path

import pytest

from strap_mcp.cros import (
    ExpressionError,
    evaluate,
    evaluate_shape,
    find_shape,
    geometry_errors,
    parse_catalog,
    read_catalog,
    section_properties,
)
from strap_mcp.steeltab import (
    ColdFormedShape,
    SteelSection,
    SteelType,
    parse_ascii,
    parse_usersect,
    read_usersect,
    render_ascii,
)

TMP = Path(__file__).parent / "_tmp_phase_c"
DEMO = os.environ.get("STRAP_DEMO_DIR")
INSTALL = Path(DEMO).parent if DEMO else None
needs_install = pytest.mark.skipif(INSTALL is None, reason="set STRAP_DEMO_DIR")


@pytest.fixture
def tmp():
    TMP.mkdir(exist_ok=True)
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


# --- safe expression evaluator ---------------------------------------------------
def test_arithmetic_and_degrees():
    assert evaluate("(A - B) / 2", {"a": 10, "B": 4}) == 3
    assert math.isclose(evaluate("cos(60)", {}), 0.5)
    assert math.isclose(evaluate("2 * R * sin(30)", {"R": 5}), 5)
    assert evaluate("B+C < D+E", {"B": 1, "C": 1, "D": 1, "E": 2}) is True


@pytest.mark.parametrize("expr", [
    "__import__('os').system('x')", "A.real", "(lambda: 1)()", "A ** 2", "open('f')",
    "[1][0]", "A if B else C",
])
def test_unsafe_or_unsupported_syntax_rejected(expr):
    with pytest.raises(ExpressionError):
        evaluate(expr, {"A": 1, "B": 1, "C": 1})


def test_unknown_name_and_zero_division():
    with pytest.raises(ExpressionError, match="unknown name"):
        evaluate("Q + 1", {})
    with pytest.raises(ExpressionError, match="division by zero"):
        evaluate("1 / A", {"A": 0})


# --- catalog grammar ---------------------------------------------------------------
CATALOG = """/Sections
Box@box_s.bmp
Plate@plate_s.bmp
Twin holes@twin_s.bmp
/end
Box@box_b.bmp
/param
B = Width
H = Height
T = Wall
/Vars
C = H - T - T
E = B - T - T
/Check
C<0
Height hole error definition
/Definition
B,0
0,H
-B,0
0,-H
@JUMP
T,T
E,0
0,C
-E,0
0,-C
/end
Plate@plate_b.bmp
/param
B = B
H = H
/vars
X = B
/Definition
X,0
0,H
-X,0
/Dimlines
0,1,Horizontal
/end
Twin holes@twin_b.bmp
/param
B = B
D = D
/Definition
B,0
0,B
-B,0
@JUMP
D,D
D,0
0,D
-D,0
@JUMP
B-D-D-D,0
D,0
0,D
-D,0
/end
"""


def test_parse_catalog_blocks_and_extras():
    cat = parse_catalog(CATALOG)
    assert list(cat) == ["Box", "Plate", "Twin holes"]
    assert cat["Box"].labels == ["Width", "Height", "Wall"]
    assert cat["Box"].checks == [("C<0", "Height hole error definition")]
    assert cat["Plate"].vars == [("X", "B")]                       # lower-case /vars
    assert cat["Plate"].extras == {"Dimlines": ["0,1,Horizontal"]}
    assert "0,1,Horizontal" not in cat["Plate"].definition
    assert find_shape(cat, " box ").name == "Box"


def test_hollow_box_exact():
    r = evaluate_shape(parse_catalog(CATALOG)["Box"], {"Width": 200, "Height": 300, "Wall": 10})
    p = r["properties"]
    assert r["check_errors"] == []
    assert math.isclose(p["area"], 200 * 300 - 180 * 280)
    assert math.isclose(p["Ix"], 200 * 300**3 / 12 - 180 * 280**3 / 12)
    assert math.isclose(p["Iy"], 300 * 200**3 / 12 - 280 * 180**3 / 12)
    assert p["centroid"] == {"x": 100.0, "y": 150.0}
    assert math.isclose(p["Sx_top"], p["Ix"] / 150)


def test_catalog_check_fires():
    r = evaluate_shape(parse_catalog(CATALOG)["Box"], {"Width": 200, "Height": 30, "Wall": 20})
    assert r["check_errors"] == ["Height hole error definition"]
    assert "properties" not in r


def test_implicit_closure_and_dims_by_internal_name():
    r = evaluate_shape(parse_catalog(CATALOG)["Plate"], {"b": 40, "h": 10})
    assert math.isclose(r["properties"]["area"], 400)


def test_jump_is_relative_to_contour_start():
    """Second hole: 'B-3D, 0' from the FIRST HOLE's start → symmetric layout."""
    r = evaluate_shape(parse_catalog(CATALOG)["Twin holes"], {"B": 100, "D": 20})
    holes = r["contours"][1:]
    xs = [sum(x for x, _ in h) / len(h) for h in holes]
    assert [round(x, 9) for x in xs] == [30.0, 70.0]
    assert math.isclose(r["properties"]["centroid"]["x"], 50.0)
    assert math.isclose(r["properties"]["area"], 100 * 100 - 2 * 20 * 20)


def test_missing_dimension():
    with pytest.raises(ValueError, match="missing dimensions"):
        evaluate_shape(parse_catalog(CATALOG)["Box"], {"Width": 1})


def test_geometry_errors_catch_hole_outside():
    outer = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert geometry_errors([outer, [(1, 1), (2, 1), (2, 2)]]) == []
    assert geometry_errors([outer, [(20, 1), (22, 1), (22, 2)]])


def test_l_section_product_of_inertia_and_principal():
    # 100x100 L, 10 thick: known results (equal-leg angle about centroidal axes)
    l_shape = [(0, 0), (100, 0), (100, 10), (10, 10), (10, 100), (0, 100)]
    p = section_properties([l_shape])
    assert math.isclose(p["area"], 1900)
    assert math.isclose(p["centroid"]["x"], p["centroid"]["y"])
    assert p["Ixy"] < 0                         # legs along +x and +y
    assert math.isclose(p["I_principal_max"] + p["I_principal_min"], p["Ix"] + p["Iy"])
    assert math.isclose(abs(p["principal_angle_deg"]), 45, abs_tol=1e-9)


def test_cw_contour_is_normalised():
    ccw = [(0, 0), (4, 0), (4, 2), (0, 2)]
    assert section_properties([ccw])["area"] == section_properties([ccw[::-1]])["area"] == 8


# --- steel ASCII ----------------------------------------------------------------
# Row values from the help's own example (UB 203x133x25, items 1-12).
UB_ITEMS = [250.0, 203.2, 133.4, 5.8, 7.8, 172.3,
            2360.0, 310.0, 260.0, 71.4, 0.876, 25.4] + [0.0] * 24


def test_steel_ascii_round_trip_and_columns():
    text = render_ascii([SteelType("UB", 1, [SteelSection("203x133x25", UB_ITEMS)])])
    lines = text.split("\r\n")
    header = lines[0]                                # '#', name in 2-9, code in column 14
    assert header[0] == "#" and header[1:9].strip() == "UB" and header[9:13] == "    "
    assert header[13] == "1"
    assert lines[1][1:17].strip() == "203x133x25"
    assert lines[1][17:27] == "   250.000"
    assert all("." in lines[r][c:c + 10] for r in range(1, 7) for c in range(17, 77, 10))
    assert lines[7] == "END"
    back = parse_ascii(text)
    assert back[0].sections[0].items == UB_ITEMS
    assert back[0].sections[0].named(1)["Ix"] == 2360.0


def test_steel_ascii_reads_fortran_style_values():
    row1 = " 203x133x25      " + "".join(f"{v:>10}" for v in [".029", "6.120", ".000", ".0", "1.", "-.5"])
    rest = [" " * 17 + "".join(f"{'.000':>10}" for _ in range(6)) for _ in range(5)]
    t = parse_ascii("\n".join(["#UB        1", row1, *rest, "END"]))
    assert t[0].sections[0].items[:6] == [0.029, 6.12, 0.0, 0.0, 1.0, -0.5]


@pytest.mark.parametrize("bad", [
    SteelType("TOOLONGNAME", 1, []),
    SteelType("UB", 99, []),
    SteelType("UB", 1, [SteelSection("x", [1.0] * 35)]),
    SteelType("UB", 1, [SteelSection("x" * 17, [1.0] * 36)]),
    SteelType("UB", 1, [SteelSection("x", [1e12] + [1.0] * 35)]),
])
def test_steel_ascii_validation(bad):
    with pytest.raises(ValueError):
        render_ascii([bad])


# --- USERSECT.DAT ------------------------------------------------------------------
USERSECT = (
    "C section           \r\n"
    "END\r\n"
    "C section           \r\n"
    "  3  2 0        0. 1   0.   0   0   3\r\n"
    "   1.   0.   0.   0.   0.   0.   0.   0.\r\n"
    "   0.   1.   0.   0.   0.   0.   0.   0.\r\n"
    "Width\r\n"
    "Height\r\n"
    "  -1.   0.   0.   0.   0.   0.   0.   0.\r\n"
    "   0.   1.   0.   0.   0.   0.   0.   0.\r\n"
    "   1.   0.   0.   0.   0.   0.   0.   0.\r\n"
    "END\r\n"
    "      \r\n"
)


def test_usersect_lossless_and_writer_matches_original():
    f = parse_usersect(USERSECT)
    assert f.render() == USERSECT
    sh = f.shapes[0]
    assert (sh.nseg, sh.npar, sh.first_horizontal, sh.ityp) == (3, 2, 1, 3)
    assert sh.render() == [ln for ln in USERSECT.split("\r\n")[2:12]]
    assert sh.segment_lengths([60, 200]) == [-60, 200, 60]


def test_usersect_add_shape():
    f = parse_usersect(USERSECT)
    hat = ColdFormedShape(
        title="Flat plate", nseg=1, npar=1, ityp=50,
        param_from_segments=[[1]], prompts=["Width"], segments_from_params=[[1]])
    assert f.add(hat) == 2
    out = f.render()
    assert out.endswith("Flat plate\r\n  1  1 0        0. 0   0.   0   0  50\r\n"
                        "   1.   0.   0.   0.   0.   0.   0.   0.\r\nWidth\r\n"
                        "   1.   0.   0.   0.   0.   0.   0.   0.\r\nEND\r\n      \r\n")
    again = parse_usersect(out)
    assert [s.title for s in again.shapes] == ["C section           ", "Flat plate"]
    with pytest.raises(ValueError, match="already exists"):
        again.add(hat)


@pytest.mark.parametrize("kwargs", [
    {"nseg": 15, "npar": 1},
    {"nseg": 1, "npar": 8},
    {"nseg": 2, "npar": 1},          # only one segment row given
])
def test_usersect_limits(kwargs):
    shape = ColdFormedShape(title="x", param_from_segments=[[1]] * kwargs["npar"],
                            prompts=["p"] * kwargs["npar"],
                            segments_from_params=[[1]], **kwargs)
    with pytest.raises(ValueError):
        shape.render()


# --- tools -------------------------------------------------------------------
server = pytest.importorskip("strap_mcp.server")


def test_tool_cros_properties_with_strap_line(tmp):
    cat = tmp / "crosec.atr"
    cat.write_text(CATALOG, encoding="latin-1")
    r = server.cros_section_properties("Box", json.dumps({"Width": 0.2, "Height": 0.3, "Wall": 0.01}),
                                       strap_property_no=7, catalog_path=str(cat))
    assert r["strap_property_line"].split()[:2] == ["7", "A"]
    assert "contours" not in r
    assert "error" in server.cros_section_properties("Nope", "{}", catalog_path=str(cat))


def test_tool_coldformed_dry_run_and_write(tmp, monkeypatch):
    path = tmp / "usersect.dat"
    path.write_bytes(USERSECT.encode("latin-1"))
    shape = {"title": "Flat plate", "nseg": 1, "npar": 1, "ityp": 50,
             "param_from_segments": [[1]], "prompts": ["Width"], "segments_from_params": [[1]]}
    monkeypatch.setenv("STRAP_MCP_DRY_RUN", "1")
    r = server.coldformed_add_shape(json.dumps(shape), usersect_path=str(path))
    assert r["dry_run"] and path.read_bytes() == USERSECT.encode("latin-1")
    monkeypatch.delenv("STRAP_MCP_DRY_RUN")
    r = server.coldformed_add_shape(json.dumps(shape), usersect_path=str(path))
    assert r["written"] and r["steel_table_item_30"] == 200
    assert Path(r["backup"]).read_bytes() == USERSECT.encode("latin-1")
    listed = server.coldformed_list_shapes("Flat plate", "[25]", usersect_path=str(path))
    assert listed["segment_lengths"] == [25.0]


def test_tool_steel_table_write_and_read(tmp):
    types = [{"name": "UB", "code": 1, "sections": [{"title": "203x133x25", "items": UB_ITEMS}]}]
    r = server.steel_table_write(json.dumps(types), model_dir=str(tmp))
    assert r["ok"]
    back = server.steel_table_read(r["path"])
    assert back["types"][0]["sections"][0]["items"]["weight_kg_m_x10"] == 250.0


# --- corpus (real install files, read-only) ------------------------------------------
@needs_install
def test_install_crosec_catalog():
    cat = read_catalog(INSTALL / "crosec.atr")
    assert len(cat) == 30
    rhs = evaluate_shape(find_shape(cat, "RHS section"), {"B": 200, "H": 300, "T1": 10, "T2": 10})
    assert math.isclose(rhs["properties"]["area"], 9600)
    hexagon = evaluate_shape(find_shape(cat, "Hexagon"), {"B": 100})
    assert math.isclose(hexagon["properties"]["area"], 3 * math.sqrt(3) / 2 * 100**2, rel_tol=1e-9)
    deck = evaluate_shape(find_shape(cat, "4 voids deck"),
                          dict(A=1200, B=600, C=60, D=150, E=150, F=150, G=200))
    assert math.isclose(deck["properties"]["centroid"]["x"], 600, abs_tol=1e-6)


@needs_install
def test_install_usersect_lossless_and_regenerable():
    path = INSTALL / "usersect.dat"
    f = read_usersect(path)
    assert f.render() == path.read_bytes().decode("latin-1")
    for sh, block in zip(f.shapes, f.raw_blocks):
        assert sh.render() == block[-len(sh.render()):], sh.title

"""Results reading and MCP-side load combinations.

``data/strap_reactions_grid_slab.csv`` is real STBatch output from a licensed
STRAP: the converter's GRID slab model (DEAD 393 kN, LIVE 187 kN) solved in the
GUI, case 3 a '/ LOAD COMBINATIONS' case from the ASCII loads file - which STRAP
left at zero.
"""

import json
from pathlib import Path

import pytest

from strap_mcp.strapresults import (
    combine,
    envelope,
    parse_combinations,
    parse_results,
    reaction_sums,
    results_template,
    strap_paste_text,
)

REAL = (Path(__file__).parent / "data" / "strap_reactions_grid_slab.csv").read_text()

BEAMS = """LOADS
1 , DEAD
2 , LIVE
REACTIONS
1 , 1 , 0 , 0 , 10.0 , 0 , 0 , 0
1 , 2 , 0 , 0 , 4.0 , 0 , 0 , 0
2 , 1 , 0 , 0 , 10.0 , 0 , 0 , 0
2 , 2 , 0 , 0 , 4.0 , 0 , 0 , 0
DEFLECTIONS
3 , 1 , 0 , 0 , -0.002 , 0 , 0 , 0
3 , 2 , 0 , 0 , -0.001 , 0 , 0 , 0
BEAM RESULTS
1 , 1 , 1 , 0 , 0 , 10.0 , 0 , 0 , 0.0
1 , 1 , 3 , 0 , 0 , -10.0 , 0 , 0 , 25.0
1 , 2 , 1 , 0 , 0 , 4.0 , 0 , 0 , 0.0
1 , 2 , 3 , 0 , 0 , -4.0 , 0 , 0 , 10.0
"""


def test_real_strap_output_parses_and_sums():
    r = parse_results(REAL)
    assert r.loads == {1: "DEAD", 2: "LIVE", 3: "1.4D + 1.6L"} and not r.by_combination
    sums = reaction_sums(r)
    assert sums[1][2] == pytest.approx(393.0, abs=0.01)
    assert sums[2][2] == pytest.approx(187.0, abs=0.01)
    assert sums[3][2] == 0.0                     # STRAP ignored the ASCII combination
    combined = combine(r, parse_combinations(["1 1.4 2 1.6"]))
    assert combined["C1"]["reaction_sum"][2] == pytest.approx(1.4 * 393 + 1.6 * 187, abs=0.05)


def test_beam_ends_combinations_and_envelope():
    r = parse_results(BEAMS)
    assert r.beam_ends[(1, 1)] == [[1, 0, 0, 10.0, 0, 0, 0.0], [3, 0, 0, -10.0, 0, 0, 25.0]]
    combos = parse_combinations([{"name": "ULS", "factors": {"1": 1.4, "2": 1.6}},
                                 {"name": "SLS", "factors": {1: 1.0, 2: 1.0}}])
    c = combine(r, combos)
    assert c["ULS"]["reaction_sum"][2] == pytest.approx(2 * (14 + 6.4))
    assert c["ULS"]["beam_ends"][1][1][6] == pytest.approx(1.4 * 25 + 1.6 * 10)
    assert c["SLS"]["deflections"][3][2] == pytest.approx(-0.003)
    env = envelope(c)
    assert env[1]["M3_JB"]["max"] == pytest.approx(51.0) and env[1]["M3_JB"]["max_by"] == "ULS"
    assert env[1]["M3_JB"]["min_by"] == "SLS"
    assert strap_paste_text(combos) == "TITLE  ULS\n1  1.4  2  1.6\nTITLE  SLS\n1  1  2  1\n"


def test_refuses_to_combine_strap_combinations_and_unknown_cases():
    r = parse_results("LOADS\n1 , DEAD\nCOMBINATIONS\n1 , ULS\nREACTIONS\n1 , 1 , 0 , 0 , 5 , 0 , 0 , 0\n")
    assert r.by_combination
    with pytest.raises(ValueError, match="STRAP combinations"):
        combine(r, parse_combinations(["1 1.4"]))
    with pytest.raises(ValueError, match="not in the results"):
        combine(parse_results(BEAMS), parse_combinations(["1 1.4 5 1.6"]))
    with pytest.raises(ValueError):
        parse_combinations(["1 1.4 2"])


def test_template_follows_stbatch_help():
    t = results_template(elements=True, length_unit="m", weight_unit="kn").splitlines()
    assert t[0] == "[REPORT]" and t[-1] == "[END]"
    assert "#SET UNITS LENGTH M" in t and "#SET UNITS WEIGHT KN" in t
    i = t.index("#LOOP BRESULTS NEEDS FORCES")
    assert t[i + 1] == "#LOOP BYLOAD" and "#BEAM_JA" in t[i + 2] and "#BEAM_JB" in t[i + 3]
    assert "#BRES_M3B" in t[i + 3]
    assert "#LOOP ERESULTS NEEDS MOMENT" in t
    with pytest.raises(ValueError):
        results_template(length_unit="furlong")


def test_tools_offline(tmp_path_factory=None):
    server = pytest.importorskip("strap_mcp.server")
    folder = Path(__file__).parent / "_tmp_results"
    folder.mkdir(exist_ok=True)
    try:
        f = folder / "out.csv"
        f.write_text(REAL)
        r = server.strap_combine_results(str(f), json.dumps(["1 1.4 2 1.6"]))
        assert r["ok"] and r["rows_are"] == "load cases"
        assert r["combinations"]["C1"]["reaction_sum"][2] == pytest.approx(849.4, abs=0.05)
        assert r["strap_paste_text"].startswith("TITLE  C1")
        miss = server.strap_read_results(model=1, model_dir=str(folder))
        assert miss["ok"] is False and "solve it in STRAP first" in miss["error"]
    finally:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)


def test_design_tables_follow_beamd_lines(tmp_path_factory=None):
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_autostrap_manual import ROLES, bay_frame
    from strap_mcp.dxf2strap import Options, convert
    from strap_mcp.strapresults import design_tables

    m = convert(bay_frame(), Options(roles=ROLES, beam_piece_length=2.0))
    bd = m.report["beamd"]
    nodes = [c["support_node"] for c in bd["columns"]]
    assert all(n is not None for n in nodes) and len(nodes) == 6
    rows = ["LOADS", "1 , DEAD", "2 , LIVE", "REACTIONS"]
    for n in nodes:
        rows += [f"{n} , 1 , 0 , 0 , 10 , 0 , 0 , 0", f"{n} , 2 , 0 , 0 , 4 , 0 , 0 , 0"]
    rows.append("BEAM RESULTS")
    for b in range(1, m.report["beam_members"] + 1):
        for case in (1, 2):
            rows += [f"{b} , {case} , 0 , 0 , 0 , 1 , 0 , 0 , {b}",
                     f"{b} , {case} , 0 , 0 , 0 , -1 , 0 , 0 , {-b}"]
    r = parse_results("\n".join(rows))
    t = design_tables(r, bd, parse_combinations(["1 1.4 2 1.6"]))
    c1 = t["columns"][0]["reactions"]
    assert c1["1 DEAD"][2] == 10 and c1["2 LIVE"][2] == 4 and c1["C1"][2] == pytest.approx(20.4)
    long = next(b for b in t["beams"] if b["length_m"] == pytest.approx(12.0))
    pts = long["results"]["1 DEAD"]["points"]
    stations = [p["at_m"] for p in pts]
    assert stations == sorted(stations) and stations[0] == 0 and stations[-1] == pytest.approx(12.0)
    assert len(pts) == 2 * 6                                  # 12 m in pieces of 2 m
    assert long["results"]["C1"]["V3_abs_max"] == pytest.approx(3.0)

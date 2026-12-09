"""Tests for the delimited report parser."""

from strap_mcp.results import parse_report


def test_parse_documented_example():
    text = (
        "NODES\n"
        "1 , 0.000 , 0.000 , 0.000\n"
        "2 , 5.000 , 0.000 , 0.000\n"
        "\n"
        "RESTRAINTS\n"
        "1 ,1,1,1,1,1,1,\n"
        "\n"
        "LOADS\n"
        "1,TEST1\n"
    )
    report = parse_report(text)
    headings = [s.heading for s in report.sections]
    assert headings == ["NODES", "RESTRAINTS", "LOADS"]
    assert report.section("NODES").rows == [["1", "0.000", "0.000", "0.000"],
                                            ["2", "5.000", "0.000", "0.000"]]
    assert report.section("RESTRAINTS").rows == [["1", "1", "1", "1", "1", "1", "1", ""]]


def test_parse_single_cell_line_becomes_new_heading():
    # A heading with no preceding blank line (report templates should emit a
    # blank/heading, but the parser must still recover).
    text = "NODES\n1,0,0,0\nLOADS\n1,TEST\n"
    report = parse_report(text)
    assert [s.heading for s in report.sections] == ["NODES", "LOADS"]

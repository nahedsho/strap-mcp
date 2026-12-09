"""Tests for the AutoSTRAP DXF inspection and readiness audit."""

import shutil
from pathlib import Path

import pytest

from strap_mcp.autostrap import audit_dxf, parse_dxf


@pytest.fixture
def tmp_path():
    """Local temp dir under tests/ (the system temp root is not writable here)."""
    base = Path(__file__).parent / "_tmp_autostrap"
    base.mkdir(exist_ok=True)
    yield base
    shutil.rmtree(base, ignore_errors=True)

_WELL_FORMED = """0
SECTION
2
TABLES
0
LAYER
2
BEAMS
0
LAYER
2
COLUMNS
0
ENDSEC
0
SECTION
2
ENTITIES
0
LINE
8
BEAMS
0
LINE
8
BEAMS
0
TEXT
8
BEAMS
1
20/70
0
LWPOLYLINE
8
COLUMNS
70
1
0
LINE
8
WALLS
0
LINE
8
WALLS
0
ENDSEC
0
EOF
"""

_SINGLE_MIXED_LAYER = """0
SECTION
2
ENTITIES
0
LINE
8
ALL
0
LWPOLYLINE
8
ALL
70
1
0
TEXT
8
ALL
1
beam
0
ENDSEC
0
EOF
"""


def _write(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / name
    p.write_text(body, encoding="ascii")
    return p


def test_parse_counts_layers_and_entities(tmp_path):
    summary = parse_dxf(_write(tmp_path, "ok.dxf", _WELL_FORMED))
    assert summary.entity_count == 6
    # Layers used by entities include one not declared in the TABLES section.
    assert summary.used_layers == ["BEAMS", "COLUMNS", "WALLS"]
    assert summary.by_layer["BEAMS"]["LINE"] == 2
    assert summary.by_layer["BEAMS"]["TEXT"] == 1
    assert summary.by_layer["COLUMNS"]["LWPOLYLINE"] == 1
    assert summary.text_samples["BEAMS"] == ["20/70"]


def test_audit_passes_well_formed_drawing(tmp_path):
    findings = audit_dxf(parse_dxf(_write(tmp_path, "ok.dxf", _WELL_FORMED)))
    levels = {f.level for f in findings}
    assert "fail" not in levels
    assert "warn" not in levels
    assert any("height" in f.message for f in findings)


def test_audit_warns_on_single_mixed_layer(tmp_path):
    findings = audit_dxf(parse_dxf(_write(tmp_path, "mix.dxf", _SINGLE_MIXED_LAYER)))
    msgs = " ".join(f.message for f in findings if f.level == "warn")
    assert "single layer" in msgs
    assert "mixes" in msgs


def test_audit_fails_empty_drawing(tmp_path):
    findings = audit_dxf(parse_dxf(_write(tmp_path, "empty.dxf", "0\nSECTION\n0\nENDSEC\n")))
    assert findings and findings[0].level == "fail"

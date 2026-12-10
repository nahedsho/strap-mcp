"""Applying geometry/loads to an existing model via GEOINnnn.DAT (REPLACE) and
an ASCII STATnnn.DAT - STRAP manual 2021, 12.1.8 and 12.1.6.2."""

import shutil
from pathlib import Path

import pytest

from strap_mcp.modelfiles import apply_to_model

TMP = Path(__file__).parent / "_tmp_modelfiles"
GEOM = "REPLACE\n/ JOINT COORDINATES\nCOORD 2\nMODEL GRID\n1 0 0\n2 5 0\n"
LOADS = "ASCII\nDEAD\n/ BEAM LOADS\nDIST  GLOB  FX3  -0.99  B  1 TO 1\n/ END STATIC\n"


@pytest.fixture
def model():
    TMP.mkdir(exist_ok=True)
    for name, data in (("ZZMODEL.DIR", b"list"), ("GEOM001.DAT", b"bin"), ("GEOIN001.DAT", b"IGNORE\n"),
                       ("STAT001.DAT", b"\x00binary"), ("RESLT001.DAT", b"r"), ("FORCE001.DAT", b"f"),
                       ("COMB001.DAT", b"c")):
        (TMP / name).write_bytes(data)
    yield TMP
    shutil.rmtree(TMP, ignore_errors=True)


def test_apply_writes_documented_inputs_and_keeps_originals(model):
    r = apply_to_model(model, 1, GEOM, LOADS)
    assert r["ok"] and r["written"] == ["GEOIN001.DAT", "STAT001.DAT"]
    assert (model / "GEOIN001.DAT").read_text().splitlines()[0] == "REPLACE"
    assert (model / "STAT001.DAT").read_bytes().startswith(b"ASCII\r\n")
    assert (model / "STAT001.DAT.mcp-orig").read_bytes() == b"\x00binary"
    assert sorted(r["results_moved_aside"]) == ["FORCE001.DAT", "RESLT001.DAT"]
    assert (model / "RESLT001.DAT.mcp-old").exists() and (model / "COMB001.DAT").exists()
    assert "Geometry" in r["next_steps_in_strap"][0]
    apply_to_model(model, 1, GEOM, None)                       # again: first original kept
    assert (model / "STAT001.DAT.mcp-orig").read_bytes() == b"\x00binary"


def test_refuses_open_model_and_bad_files(model):
    (model / "LOCK001.DAT").write_bytes(b"")
    r = apply_to_model(model, 1, GEOM, LOADS)
    assert r["status"] == "refused" and "open in STRAP" in r["problems"][0]
    (model / "LOCK001.DAT").unlink()
    r = apply_to_model(model, 1, "IGNORE\n1 0 0\n", "DEAD\n")
    assert len(r["problems"]) == 2
    r = apply_to_model(model, 1, "REPLACE\n\n1 0 0\n", None)
    assert "blank lines" in r["problems"][0]


def test_stale_lock_left_by_stbatch_is_ignored_when_strap_is_closed(model):
    (model / "LOCK001.DAT").write_bytes(b"")
    r = apply_to_model(model, 1, GEOM, LOADS, strap_running=False)
    assert r["ok"] and "stale" in r["notes"][0]
    r = apply_to_model(model, 1, GEOM, LOADS, strap_running=True)
    assert r["status"] == "refused"

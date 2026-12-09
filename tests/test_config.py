"""Tests for install discovery."""

import tempfile
from pathlib import Path

from strap_mcp import config as cfg_mod


def test_candidate_dirs_include_documented_locations():
    joined = "|".join(cfg_mod._CANDIDATE_DIRS)
    assert r"C:\STRAP1" in joined
    assert r"C:\STRAP_15" in joined


def test_strapfolder_env_is_honoured(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "STBatch.exe").write_text("")
        monkeypatch.setenv("STRAPFOLDER", str(d))
        cfg = cfg_mod.Config.from_env()
        assert cfg.stbatch_exe is not None
        assert cfg.stbatch_exe.parent == d


def test_from_env_prefers_strap_home(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        other = d / "other"
        other.mkdir()
        monkeypatch.setenv("STRAP_HOME", str(d))
        monkeypatch.setenv("STRAPFOLDER", str(other))
        cfg = cfg_mod.Config.from_env()
        assert cfg.strap_dir == d

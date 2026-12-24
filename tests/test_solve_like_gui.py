"""SOLVE = build with STBatch, then ``SOLVE1 MODELnnn`` as the STRAP GUI does.
STBatch and the solver are replaced here, so this runs on any platform."""

from pathlib import Path

import pytest

import strap_mcp.solvehost as host
import strap_mcp.stbatch as sb


@pytest.fixture
def rig(tmp_path, monkeypatch):
    inst, model = tmp_path / "inst", tmp_path / "my model"      # a space in the path
    inst.mkdir()
    model.mkdir()
    (model / "g.dat").write_text("g")
    calls = []

    def stbatch(run_file, exe, cwd=None, **kw):
        text = run_file.read_text()
        calls.append(("stbatch", text.split("\n")[:-1]))
        if "GEOM" in text:
            (model / "GEOM002.DAT").write_bytes(b"g")
        return sb.RunResult("completed", True, 0, run_file, 1.0)

    def solve(number, folder, solver, **kw):
        calls.append(("solve", number, folder, solver.name, kw.get("idle_quick_s")))
        return sb.RunResult("completed", True, 0, folder, 2.0, ["RESLT002.DAT"], [],
                            ["RESLT002.DAT"], solution_check={"status": "ok"})

    monkeypatch.setattr(sb, "run_stbatch", stbatch)
    monkeypatch.setattr(host, "solve_hosted", solve)
    monkeypatch.setattr(sb, "_find_solve1", lambda exe: inst / "SOLVE1.exe")
    return inst, model, calls


def _run(inst, model, text):
    run = model / "run.dat"
    run.write_text(text)
    return sb.run_solve_then_reports(run, inst / "STBatch.exe", cwd=model)


def test_new_model_is_built_solved_and_reported(rig):
    inst, model, calls = rig
    (model / "GEOM001.DAT").write_bytes(b"older model")
    r = _run(inst, model, "MODEL NEW T\nGEOM g.dat\nSOLVE\nREPORT g.dat out.csv\nEND\n")
    assert r.ok and len(r.phases) == 3, r.summary()
    assert calls == [("stbatch", ["MODEL NEW T", "GEOM g.dat", "END"]),
                     ("solve", 2, model, "SOLVE1.exe", None),
                     ("stbatch", ["MODEL 2", "REPORT g.dat out.csv", "END"])]


def test_existing_model_is_only_solved(rig):
    inst, model, calls = rig
    for n in ("GEOM001.DAT", "FORCE001.DAT"):
        (model / n).write_bytes(b"x")
    assert _run(inst, model, "MODEL 1\nSOLVE\nEND\n").ok
    assert [c[0] for c in calls] == ["solve"]


def test_large_model_waits_longer_for_the_user(rig):
    inst, model, calls = rig
    for n in ("GEOM001.DAT", "FORCE001.DAT"):
        (model / n).write_bytes(b"x")
    (inst / "STRAP.INI").write_text("[SOLVER]\nNodesNoAsk=2\n")
    (model / "GEOIN001.DAT").write_text(
        "IGNORE\n/ JOINT COORDINATES\n1 0 0 0\n2 1 0 0\n3 2 0 0\n")
    _run(inst, model, "MODEL 1\nSOLVE\nEND\n")
    assert calls[0][4] == 180.0


def test_current_with_several_models_is_not_guessed(rig):
    inst, model, calls = rig
    for n in ("GEOM001.DAT", "GEOM003.DAT"):
        (model / n).write_bytes(b"x")
    r = _run(inst, model, "MODEL CURRENT\nSOLVE\nEND\n")
    assert not r.ok and "cannot tell" in r.problems[0] and calls == []


def test_default_arguments():
    assert host.default_args(Path("SOLVE1.exe")) == ["MODEL{model:03d}"]
    assert host.default_args(Path("SOLVSCR.exe")) == ["MODEL{model:03d}", "HWND{hwnd}"]

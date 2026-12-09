"""Live verification kit (Track B) and headless exports through STBatch.

Everything here *executes* STBatch, so callers must hold a licence declaration
(see :mod:`strap_mcp.licence`); this module never checks licences itself.

* :func:`run_verification` — the Track B matrix, automated, in a fresh folder:
  B1 new model → geometry → loads → solve → report → parse; B6 edit the B1
  model with an ``ADD`` file; B7 a plane grid (``MODEL GRID``, the model type
  slabs need); optionally B3 bad geometry (STBatch then shows a message box, so
  it is opt-in). Solved steps are checked for equilibrium: the reactions read
  back from the report must add up to the applied load.
  It records exit codes, created files, error files and the model number STBatch
  assigned (new GEOMnnn.DAT file). The ``*.ext`` REPORT form is never used: it
  opens a file dialog.
* :data:`EXPORTS` / :func:`export_run_file` — STAAD / StruCAD / SDNF export using
  ATIR's own report templates with a fixed output name (ATIR's shipped
  STAAD.DAT etc. use the ``*.ext`` form, which prompts).
"""

from __future__ import annotations

import json
import shutil
import time
from importlib import resources
from pathlib import Path

from .results import parse_report
from .stbatch import ReportSpec, RunFile, run_solve_then_reports

KIT_FILES = ("frame2d.geom", "frame2d.loads", "frame2d.report", "bad.geom", "add.geom",
             "grid.geom", "grid.loads")

#: step -> (reaction column 1..6, total applied load) for the equilibrium check
EQUILIBRIUM: dict[str, tuple[int, float]] = {
    "b1": (2, 100.0),       # UNIF FX2 -2 on five 10 m beams
    "b7": (3, 10.0),        # FX3 -10 at the grid centre
}

#: format -> (ATIR template in the install folder, output extension)
EXPORTS: dict[str, tuple[str, str]] = {
    "staad": ("STAAD.RPT", ".std"),
    "strucad": ("STRUCAD.RPT", ".snf"),
    "sdnf": ("XSTEEL.RPT", ".sdn"),
}


def kit_text(name: str) -> str:
    return resources.files("strap_mcp.verify_kit").joinpath(name).read_text(encoding="ascii")


def _files(folder: Path) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in folder.iterdir() if p.is_file()}


def _models(folder: Path) -> set[int]:
    """Model numbers present in ``folder``, from their GEOMnnn.DAT files."""
    return {int(p.stem[4:]) for p in folder.iterdir()
            if p.is_file() and p.suffix.upper() == ".DAT" and p.stem.upper().startswith("GEOM")
            and p.stem[4:].isdigit()}


def _step(name: str, folder: Path, run: RunFile, exe: Path, timeout: int,
          **runner: object) -> dict:
    run_path = folder / f"run_{name}.dat"
    run.write(run_path)
    before_models = _models(folder)
    try:
        result = run_solve_then_reports(run_path, exe, cwd=folder, timeout_s=timeout, **runner)
    except Exception as exc:                      # launch failures
        return {"step": name, "status": "error", "ok": False,
                "error": f"{type(exc).__name__}: {exc}"}
    summary = result.summary()
    return {
        "step": name,
        "run_file": run.render(),
        **{k: summary[k] for k in ("status", "ok", "returncode", "seconds",
                                   "created_or_modified", "result_files", "missing_outputs",
                                   "problems", "still_running", "phases", "processes_seen",
                                   "ended_processes", "last_file_change_s", "stall_kind",
                                   "windows")},
        "error_files": result.error_text,
        "new_models": sorted(_models(folder) - before_models),
    }


def _check_output(step: dict, out: Path) -> None:
    """Parse the step's report; for EQUILIBRIUM steps compare the summed
    reactions of load case 1 with the applied load."""
    if not out.exists():
        return
    try:
        parsed = parse_report(out.read_text(errors="replace"), ",")
    except Exception as exc:
        step["parse_error"] = str(exc)
        return
    step["parsed_sections"] = [s.heading for s in parsed.sections]
    if step["step"] not in EQUILIBRIUM:
        return
    column, expected = EQUILIBRIUM[step["step"]]
    reactions = parsed.section("REACTIONS")
    total = 0.0
    rows = 0
    for row in reactions.rows if reactions else []:
        try:
            if int(float(row[1])) == 1:
                total += float(row[1 + column])
                rows += 1
        except (IndexError, ValueError):
            continue
    ok = rows > 0 and abs(abs(total) - expected) <= 0.01 * expected
    step["equilibrium"] = {"expected": expected, "reaction_sum": round(total, 4),
                           "reaction_rows": rows, "ok": ok}


def run_verification(exe: Path, workdir: Path, timeout: int = 600,
                     include_error_case: bool = False, **runner: object) -> dict:
    """Run the Track B matrix in ``workdir`` (created fresh). Returns the report
    and writes ``verification_report.json`` there.

    B1 new model + geometry + loads + solve + report; B6 edit that model with an
    ADD file. B3 (deliberately bad geometry) only with ``include_error_case``:
    STBatch reports input errors in a message box that waits for a click, so
    that step needs someone at the screen.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = workdir / f"verify-{stamp}"
    folder.mkdir(parents=True)
    for name in KIT_FILES:
        (folder / name).write_text(kit_text(name), encoding="ascii", newline="\r\n")

    report: dict = {"folder": str(folder), "stbatch": str(exe), "steps": []}

    def solved(name: str, run: RunFile) -> dict:
        step = _step(name, folder, run, exe, timeout, **runner)
        _check_output(step, folder / f"out_{name}.csv")
        report["steps"].append(step)
        return step

    b1 = solved("b1", RunFile(model="NEW", title="MCP verify B1", geom="frame2d.geom",
                              loads="frame2d.loads", solve=True,
                              reports=[ReportSpec("frame2d.report", "out_b1.csv")]))
    stalled = b1.get("status") == "stalled"
    model_no = next(iter(b1.get("new_models", [])), None)
    if model_no is not None and not stalled:
        solved("b6", RunFile(model=str(model_no), geom="add.geom", loads="", solve=True,
                             reports=[ReportSpec("frame2d.report", "out_b6.csv")]))
    else:
        report["steps"].append({"step": "b6", "skipped": "B1 did not create a model "
                                "(no new GEOMnnn.DAT) or is still waiting"})
    if not stalled:
        b7 = solved("b7", RunFile(model="NEW", title="MCP verify B7 grid", geom="grid.geom",
                                  loads="grid.loads", solve=True,
                                  reports=[ReportSpec("frame2d.report", "out_b7.csv")]))
        stalled = b7.get("status") == "stalled"
    if include_error_case and not stalled:
        report["steps"].append(_step("b3", folder, RunFile(model="NEW", title="MCP verify B3",
                                                           geom="bad.geom"),
                                     exe, timeout, **runner))
    steps = {s["step"]: s for s in report["steps"]}
    report["answers"] = {
        "model_new_number": model_no,
        "b1_status": b1.get("status"),
        "b1_ok": b1.get("ok"),
        "b1_equilibrium_ok": b1.get("equilibrium", {}).get("ok"),
        "b6_status": steps.get("b6", {}).get("status"),
        "b7_status": steps.get("b7", {}).get("status", "not run"),
        "model_grid_accepted": bool(steps["b7"].get("ok")
                                    and steps["b7"].get("equilibrium", {}).get("ok"))
        if "b7" in steps else None,
        "error_file_names": sorted({n for s in report["steps"] for n in s.get("error_files", {})}),
        "b3_status": steps.get("b3", {}).get("status", "not run"),
    }
    report["all_ok"] = all(s.get("ok") and s.get("equilibrium", {"ok": True}).get("ok")
                           for s in report["steps"] if s["step"] in ("b1", "b6", "b7"))
    (folder / "verification_report.json").write_text(json.dumps(report, indent=2),
                                                     encoding="utf-8")
    return report


def export_run_file(fmt: str, model: str, strap_dir: Path, folder: Path,
                    output_name: str | None = None) -> tuple[RunFile, str]:
    """Run file exporting ``model`` with ATIR's template for ``fmt``; the
    template is copied into ``folder`` so its path has no spaces."""
    if fmt not in EXPORTS:
        raise ValueError(f"format must be one of {sorted(EXPORTS)}")
    template, ext = EXPORTS[fmt]
    src = next((p for p in strap_dir.iterdir() if p.name.lower() == template.lower()), None)
    if src is None:
        raise FileNotFoundError(f"{template} not found in {strap_dir}")
    local = folder / f"mcp_{fmt}.rpt"
    shutil.copyfile(src, local)
    out = output_name or f"model_{model}{ext}"
    if " " in out:
        raise ValueError("output name must not contain spaces")
    return RunFile(model=model, reports=[ReportSpec(local.name, out)]), out

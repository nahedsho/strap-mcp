"""Live verification kit (Track B) and headless exports through STBatch.

Everything here *executes* STBatch, so callers must hold a licence declaration
(see :mod:`strap_mcp.licence`); this module never checks licences itself.

* :func:`run_verification` — the Track B matrix, automated, in a fresh folder:
  B1 new model → geometry → loads → solve → report → parse; B3 bad geometry
  (error-file naming and contents); B6 edit the B1 model with an ``ADD`` file.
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
from .stbatch import ReportSpec, RunFile, run_stbatch

KIT_FILES = ("frame2d.geom", "frame2d.loads", "frame2d.report", "bad.geom", "add.geom")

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


def _step(name: str, folder: Path, run: RunFile, exe: Path, timeout: int) -> dict:
    run_path = folder / f"run_{name}.dat"
    run.write(run_path)
    before_files, before_models = _files(folder), _models(folder)
    t0 = time.time()
    try:
        result = run_stbatch(run_path, exe, cwd=folder, timeout_s=timeout)
        summary = result.summary()
    except Exception as exc:                      # timeouts, launch failures
        return {"step": name, "error": f"{type(exc).__name__}: {exc}"}
    after_files, after_models = _files(folder), _models(folder)
    errors = {n: (folder / n).read_text(errors="replace")[-1500:] for n in result.fresh_errors}
    return {
        "step": name,
        "run_file": run.render(),
        "seconds": round(time.time() - t0, 2),
        "returncode": summary["returncode"],
        "ok": summary["ok"],
        "created": sorted(set(after_files) - set(before_files)),
        "modified": sorted(n for n in before_files if n in after_files
                           and before_files[n] != after_files[n]),
        "error_files": errors,
        "new_models": sorted(after_models - before_models),
        "stdout_tail": summary["stdout_tail"][-500:],
    }


def run_verification(exe: Path, workdir: Path, timeout: int = 600) -> dict:
    """Run the Track B matrix in ``workdir`` (created fresh). Returns the report
    and writes ``verification_report.json`` there."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = workdir / f"verify-{stamp}"
    folder.mkdir(parents=True)
    for name in KIT_FILES:
        (folder / name).write_text(kit_text(name), encoding="ascii", newline="\r\n")

    report: dict = {"folder": str(folder), "stbatch": str(exe), "steps": []}
    b1 = _step("b1", folder, RunFile(model="NEW", title="MCP verify B1", geom="frame2d.geom",
                                     loads="frame2d.loads", solve=True,
                                     reports=[ReportSpec("frame2d.report", "out_b1.csv")]),
               exe, timeout)
    out = folder / "out_b1.csv"
    if out.exists():
        try:
            b1["parsed_sections"] = [s.heading for s in
                                     parse_report(out.read_text(errors="replace"), ",").sections]
        except Exception as exc:
            b1["parse_error"] = str(exc)
    report["steps"].append(b1)

    report["steps"].append(_step("b3", folder, RunFile(model="NEW", title="MCP verify B3",
                                                       geom="bad.geom"), exe, timeout))

    model_no = next(iter(b1.get("new_models", {})), None)
    if model_no is not None:
        report["steps"].append(_step("b6", folder, RunFile(
            model=str(model_no), geom="add.geom", loads="", solve=True,
            reports=[ReportSpec("frame2d.report", "out_b6.csv")]), exe, timeout))
    else:
        report["steps"].append({"step": "b6", "skipped": "B1 did not create a GEOMnnn.DAT file"})

    report["answers"] = {
        "model_new_number": model_no,
        "b1_ok": b1.get("ok"),
        "error_file_names": sorted({n for s in report["steps"] for n in s.get("error_files", {})}),
        "b3_returncode": report["steps"][1].get("returncode"),
    }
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

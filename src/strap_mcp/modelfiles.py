"""Apply geometry and loads to an existing STRAP model through STRAP's own
documented text inputs - no STBatch, no binary files written.

STRAP manual (2021), 12.1.8 GEOINnnn.DAT: when the user opens *Geometry*,
STRAP reads the first line of GEOINnnn.DAT; ``REPLACE`` makes it rebuild the
model geometry from that file (``ADD`` adds to it), and it then sets the line
back to ``IGNORE``. 12.1.6.2 Loads: loads may be given by creating
STATnnn.DAT as an ASCII file whose first line is ``ASCII``.

:func:`apply_to_model` writes those two files into a model folder, keeps the
originals as ``*.mcp-orig`` and moves result files that would be out of date
to ``*.mcp-old``. STRAP does the rest when the model is opened.
"""

from __future__ import annotations

import shutil
from pathlib import Path

#: Files that hold results of the previous solution (out of date afterwards).
RESULT_PREFIXES = ("RESLT", "ELRES", "DFRES", "FORCE", "CONC", "POSTP", "MATRX")


def apply_to_model(folder: Path, model: int, geometry_text: str | None = None,
                   loads_text: str | None = None, strap_running: bool | None = None) -> dict:
    """``strap_running=False`` (no STRAP program running) marks a LOCKnnn.DAT as
    stale: STBatch leaves one in the folder after every build (seen live)."""
    nnn = f"{model:03d}"
    problems: list[str] = []
    notes: list[str] = []
    if not (folder / "ZZMODEL.DIR").is_file():
        problems.append(f"{folder} is not a STRAP model folder (no ZZMODEL.DIR)")
    if not (folder / f"GEOM{nnn}.DAT").is_file():
        problems.append(f"model {model} not found (no GEOM{nnn}.DAT)")
    if (folder / f"LOCK{nnn}.DAT").exists() and strap_running is False:
        notes.append(f"LOCK{nnn}.DAT is stale (no STRAP program is running; STBatch leaves "
                     "one after a build) - ignored")
    elif (folder / f"LOCK{nnn}.DAT").exists():
        problems.append(f"LOCK{nnn}.DAT exists: model {model} is open in STRAP (or STRAP did "
                        "not close cleanly). Close it in STRAP first.")
    if geometry_text is not None:
        first = geometry_text.lstrip().split(None, 1)[0].upper() if geometry_text.strip() else ""
        if first not in ("REPLACE", "ADD"):
            problems.append("the geometry must start with REPLACE or ADD (manual 12.1.8)")
    if loads_text is not None:
        first = loads_text.lstrip().split(None, 1)[0].upper() if loads_text.strip() else ""
        if first != "ASCII":
            problems.append("the loads must start with ASCII (manual 12.1.6.2)")
    if geometry_text is None and loads_text is None:
        problems.append("nothing to apply: give geometry and/or loads")
    for text in (geometry_text, loads_text):
        if text is not None and any(not ln.strip() for ln in text.strip().splitlines()):
            problems.append("blank lines are not allowed in batch files")
            break
    if problems:
        return {"ok": False, "status": "refused", "problems": problems}

    written, kept, moved = [], [], []

    def keep(path: Path) -> None:
        backup = path.with_name(path.name + ".mcp-orig")
        if path.exists() and not backup.exists():       # keep the very first original
            shutil.copy2(path, backup)
            kept.append(backup.name)

    for name, text in ((f"GEOIN{nnn}.DAT", geometry_text), (f"STAT{nnn}.DAT", loads_text)):
        if text is None:
            continue
        path = folder / name
        keep(path)
        path.write_text(text.strip() + "\n", encoding="ascii", newline="\r\n")
        written.append(name)
    for prefix in RESULT_PREFIXES:
        path = folder / f"{prefix}{nnn}.DAT"
        if path.exists():
            target = path.with_name(path.name + ".mcp-old")
            if target.exists():
                target.unlink()
            path.rename(target)
            moved.append(path.name)
    steps = []
    if geometry_text is not None:
        steps.append("open the model in STRAP and enter Geometry once: STRAP reads "
                     f"GEOIN{nnn}.DAT (REPLACE) and rebuilds the geometry, then return")
    if loads_text is not None:
        steps.append(f"enter Loads once: STRAP reads the ASCII STAT{nnn}.DAT")
    steps.append("check the model, then Solve")
    out = {"ok": True, "written": written, "originals_kept": kept,
           "results_moved_aside": moved, "next_steps_in_strap": steps}
    if notes:
        out["notes"] = notes
    return out

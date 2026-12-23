"""Is a solution STRAP wrote usable? RESLTnnn.DAT existing does not prove it.

Background (seen in a batch run on real STRAP): the solver found zero stiffness
at every degree of freedom, restrained them all, "solved" what was left and
wrote RESLTnnn.DAT. The report then printed tidy rows of zeros and ones, or
only the fixed-end forces, and nothing in it said that the solve had failed.

Two files show it, both read only:

* ``ERRnnn.TMP`` - the solver's warnings, in 96-byte records (length as a
  16-bit integer, then the text): ``Zero stiffness at node 2 in dof x1 . Dof
  was restrained``. A few of them can be harmless (STRAP manual: a local
  singularity, e.g. a node where only pinned members meet); nearly all d.o.f.
  cannot.
* ``RESLTnnn.DAT`` - not-a-number values. The report prints those as 0 or 1,
  so they are only visible in the file itself. The header starts with the
  number of load cases and of nodes (16-bit integers).
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

_RECORD = 96
_ZERO_STIFFNESS = re.compile(r"zero stiffness at node\s+(\d+)\s+in dof x(\d)", re.IGNORECASE)
#: Three or more NaN values in a row. STRAP's own demo results have none; single
#: matches can be two halves of neighbouring numbers (values are not 4-aligned).
_NAN_RUN = re.compile(rb"(?:\x00\x00\xc0[\x7f\xff]){3,}")

#: Share of the d.o.f. with zero stiffness that makes a solution meaningless.
#: Lower when the total is estimated from the node count, which also counts the
#: supports. Pinned space trusses (3 of 6) and plane trusses in space (4 of 6)
#: stay below both.
_LIMIT_KNOWN, _LIMIT_ESTIMATED = 0.9, 0.75


def read_warnings(path: Path) -> list[str]:
    """Messages of an ERRnnn.TMP file (without its title record)."""
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    out = []
    for at in range(_RECORD, len(raw) - 1, _RECORD):
        size = struct.unpack_from("<H", raw, at)[0]
        if 0 < size <= _RECORD - 2:
            text = raw[at + 2:at + 2 + size].decode("latin-1").strip(" \x00")
            if text:
                out.append(" ".join(text.split()))
    return out


def total_dof(windows: list[dict]) -> int | None:
    """The solver window's "Total no. of d.o.f.: N"."""
    for w in windows:
        texts = [t.strip() for t in w.get("texts", [])]
        for label, value in zip(texts, texts[1:]):
            if label.lower().startswith("total no. of d.o.f") and value.isdigit():
                return int(value)
    return None


def _of_last_solve(err: Path, folder: Path, model: int) -> bool:
    """ERRnnn.TMP is written after NUMB.ERR (start of a solve); an older one
    belongs to an earlier solve of the model."""
    start = folder / "NUMB.ERR"
    if not start.is_file():
        start = folder / f"GEOM{model:03d}.DAT"
    try:
        return not start.is_file() or err.stat().st_mtime >= start.stat().st_mtime - 1
    except OSError:
        return False


def _estimated_dof(folder: Path, nodes: int, directions: set[int]) -> int:
    """Upper limit: 6 per node, or 3 in a plane or grid model (NKPROG in
    NUMB.ERR is 0 for a space model)."""
    try:
        text = (folder / "NUMB.ERR").read_text(encoding="latin-1")
    except OSError:
        text = ""
    m = re.search(r"NKPROG=\s*(\d+)", text)
    in_plane = ({3} <= directions <= {3, 4, 5}) or ({1, 2} <= directions <= {1, 2, 6})
    return nodes * (3 if m and int(m.group(1)) and in_plane else 6)


def check_solution(folder: Path, model: int, dof: int | None = None,
                   fresh: set[str] | None = None) -> dict:
    """Judge RESLTnnn.DAT of ``model``.

    ``status``: ``ok``; ``warnings`` (usable, STRAP warned about some d.o.f.);
    ``invalid`` (the numbers mean nothing; ``reasons`` says why); ``unknown``
    (RESLTnnn.DAT could not be read). ``dof`` is the total from the solver
    window when known. ``fresh`` limits the check of the warnings to files the
    run wrote; without it an ERRnnn.TMP older than the last solve is ignored.
    """
    result = folder / f"RESLT{model:03d}.DAT"
    err = folder / f"ERR{model:03d}.TMP"
    try:
        raw = result.read_bytes()
    except OSError as exc:
        return {"status": "unknown", "reasons": [f"{result.name} could not be read: {exc}"]}
    reasons: list[str] = []
    out: dict = {}

    nans = sum(len(m.group()) // 4 for m in _NAN_RUN.finditer(raw))
    if nans:
        out["nan_values"] = nans
        reasons.append(f"{result.name} holds {nans} not-a-number values, which a report prints "
                       "as 0 or 1")

    current = (err.name.upper() in {n.upper() for n in fresh} if fresh is not None
               else err.is_file() and _of_last_solve(err, folder, model))
    messages = read_warnings(err) if current else []
    if messages:
        pairs = {(int(m.group(1)), int(m.group(2))) for m in map(_ZERO_STIFFNESS.search, messages)
                 if m}
        out["solver_warnings"] = len(messages)
        out["first_warnings"] = messages[:5]
        out["zero_stiffness_dof"] = len(pairs)
        limit = _LIMIT_KNOWN
        if not dof and len(raw) >= 4:
            dof = _estimated_dof(folder, struct.unpack_from("<2H", raw)[1], {d for _, d in pairs})
            limit = _LIMIT_ESTIMATED
            out["total_dof_estimated"] = dof
        elif dof:
            out["total_dof"] = dof
        if dof and len(pairs) >= limit * dof:
            most = "" if limit == _LIMIT_KNOWN else "at most "
            reasons.append(f"the solver found zero stiffness at {len(pairs)} of {most}{dof} d.o.f. "
                           "and restrained them, so almost nothing was left to solve")
    out = {"status": "invalid" if reasons else "warnings" if messages else "ok", **out}
    if reasons:
        out["reasons"] = reasons
    return out


def explain(check: dict) -> str | None:
    """One line for ``problems`` / ``error``; None when there is nothing to say."""
    if check["status"] == "invalid":
        return ("the solution is NOT usable although RESLTnnn.DAT was written: "
                + "; ".join(check["reasons"]) + ". Do not use these results. Check the materials, "
                "properties and supports; if they are right (or other models fail the same way), "
                "the STRAP installation itself may be damaged: repair or reinstall it.")
    if check["status"] == "warnings":
        return (f"the solver gave {check['solver_warnings']} warning(s), e.g. "
                f"\"{check['first_warnings'][0]}\": check that these nodes are meant to be free "
                "there (local singularities can be harmless)")
    if check["status"] == "unknown":
        return "the solution could not be checked: " + "; ".join(check["reasons"])
    return None

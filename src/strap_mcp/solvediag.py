"""Try every documented way of solving a built model, in one call.

Background (seen on a licensed install): STBatch's SOLVE stops after
"Creating matrix d.o.f N out of N" once STBatch (the solver's parent) has
exited, and the hosted solve (this MCP's window as the parent) never starts
the assembly. The STBatch help says it is run "from the Command Line (DOS)";
the MCP used to start it with no console at all.

:func:`diagnose_solve` runs the variants one after another on the same model
and stops at the first one that writes a fresh RESLTnnn.DAT. It counts as
solved only when those results are usable (:mod:`strap_mcp.solutioncheck`);
unusable results also end the search, since the start method did its job:

* ``solve1`` - ``SOLVE1 MODELnnn`` in the model folder, as the STRAP GUI does
  (the MCP default; solves on a licensed STRAP 2025)
* ``detached`` - STBatch with no console (the old default)
* ``console`` - STBatch through cmd.exe in a console of its own, as the help
  describes
* ``console_install`` - the same, started in the STRAP program folder with
  ``MODEL n DIR <folder>`` (documented run-file form)
* ``hosted`` - the solver started directly with this MCP's window as parent

Between attempts an interrupted-solution backup (MATRXnnn.DAT) is renamed,
so STRAP never asks "Resume solution". Nothing is clicked or typed.
"""

from __future__ import annotations

import time
from pathlib import Path

from .solutioncheck import check_solution, explain
from .solvehost import solve_hosted
from .stbatch import run_stbatch, solve_checks

VARIANTS = ("solve1", "detached", "console", "console_install", "hosted")

_KEEP = ("status", "ok", "seconds", "stall_kind", "fresh_errors", "error_text", "problems",
         "processes_seen", "ended_processes", "still_running", "process_details",
         "windows", "host_messages", "command_line")


def _fresh_results(folder: Path, model: int, since: float) -> bool:
    f = folder / f"RESLT{model:03d}.DAT"
    return f.is_file() and f.stat().st_mtime >= since - 1


def diagnose_solve(model: int, folder: Path, exe: Path, strap_dir: Path | None,
                   solver: Path | None, solve1: Path | None = None, variants: tuple[str, ...] = VARIANTS,
                   idle_s: float = 180.0, end_processes: bool = True,
                   capture: bool = True, timeout_s: int = 900) -> dict:
    attempts = []
    solved_by = None
    unusable = None
    for variant in variants:
        problems, actions = solve_checks(str(model), True, folder, strap_dir,
                                         clear_solver_backup=True)
        entry: dict = {"variant": variant, "actions": actions}
        if problems:
            entry.update(status="refused", problems=problems)
            attempts.append(entry)
            if any("already running" in p for p in problems):
                break                      # STRAP is open: no variant can work
            continue
        t0 = time.time()
        if variant in ("hosted", "solve1"):
            prog = solver if variant == "hosted" else solve1
            if prog is None:
                entry.update(status="skipped", problems=[
                    ("SOLVSCR.EXE" if variant == "hosted" else "SOLVE1.EXE") + " not found"])
                attempts.append(entry)
                continue
            result = solve_hosted(model, folder, prog, timeout_s=timeout_s, idle_s=idle_s,
                                  end_processes=end_processes, capture=capture)
            summary = result.summary()
            summary.update(command_line=result.command_line, host_messages=result.host_messages)
        else:
            run = folder / "mcp_diag_solve.dat"
            run.write_text(f"MODEL {model}\nSOLVE\nEND\n", encoding="ascii", newline="\r\n")
            result = run_stbatch(run, exe, cwd=folder, timeout_s=timeout_s, idle_s=idle_s,
                                 end_processes=end_processes, capture=capture,
                                 console=variant.startswith("console"),
                                 launch_dir=exe.parent if variant == "console_install" else None)
            summary = result.summary()
        entry.update({k: summary.get(k) for k in _KEEP if k in summary})
        entry["results_written"] = _fresh_results(folder, model, t0)
        check = None
        if entry["results_written"]:
            check = summary.get("solution_check") or check_solution(folder, model)
            entry["solution_check"] = check
        entry["solved"] = check is not None and check["status"] in ("ok", "warnings")
        attempts.append(entry)
        if check and check["status"] == "invalid":
            unusable = variant
            break
        if entry["solved"]:
            solved_by = variant
            break
    out = {"model": model, "folder": str(folder), "solved_by": solved_by, "attempts": attempts}
    if solved_by:
        out["advice"] = (f"'{solved_by}' solved the model. Use it from now on "
                         + ("(set STRAP_MCP_CONSOLE=1)" if solved_by == "console" else
                            "(set STRAP_MCP_CONSOLE=1 and STRAP_MCP_LAUNCH_FROM=install)"
                            if solved_by == "console_install" else
                            "(strap_solve_hosted with solver='SOLVSCR.EXE')"
                            if solved_by == "hosted" else
                            "(strap_run and strap_solve_hosted already do)"
                            if solved_by == "solve1" else "(STBatch's own SOLVE)")
                         + ".")
        if check["status"] == "warnings":
            out["advice"] += f" Note: {explain(check)}."
    elif unusable:
        out["advice"] = (f"'{unusable}' ran the solver to the end, but {explain(check)} "
                         "Starting the solver another way does not change the model, so the "
                         "remaining variants were not tried. Solve the same model in STRAP "
                         "itself to compare.")
    else:
        out["advice"] = ("No variant finished the solution. Solve in STRAP itself: main menu, "
                         "'Solve' several models in series (select the models, OK). Then read "
                         "results with a REPORT run (strap_run 'MODEL n' + 'REPORT ...'). "
                         "Send 'attempts' to ATIR support: it shows where each variant stopped.")
    return out

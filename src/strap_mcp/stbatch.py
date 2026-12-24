"""STBatch run-file builder and subprocess executor.

The run file is a short ASCII command file (``stbatch run_file``). Documented
commands, from ``stbatch.chm``:

    MODEL  CURRENT | NEW (DIR folder) title | nnn (DIR folder)
    GEOM   geoin_filename            (optional; without name -> GEOINnnn.DAT)
    LOADS  loads_filename            (optional; without name -> recalculate loads)
    SOLVE                            (optional; required for NEW when results asked)
    REPORT report_filename output_filename | *.ext header | * header
    END                              (required, last)

The ``*.ext header`` / ``* header`` REPORT forms *prompt* for a file name, which
would open a dialog; we always use a fixed ``output_filename`` so STBatch runs
headless (see Track B8).
"""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .solutioncheck import check_solution, explain, total_dof
from .wincapture import (
    capture_windows,
    is_message_box,
    list_windows,
    public,
    screenshot,
    window_key,
    window_text_summary,
)


@dataclass
class ReportSpec:
    report_file: str
    output_file: str


@dataclass
class RunFile:
    """A STBatch run file."""

    model: str = "CURRENT"            # CURRENT | NEW | <int>
    title: str | None = None          # required when model == NEW
    directory: str | None = None      # DIR folder
    geom: str | None = None           # geometry input file name (or "" for GEOINnnn.DAT)
    loads: str | None = None          # loads input file name (or "" to recalculate)
    solve: bool = False
    reports: list[ReportSpec] = field(default_factory=list)

    def render(self) -> str:
        if self.directory and " " in self.directory:
            # STBatch separates run-file tokens by whitespace; an unquoted DIR
            # path containing spaces would be mis-parsed. Prefer omitting DIR
            # and running with cwd=<folder>.
            raise ValueError(
                "directory path contains spaces; STBatch cannot be assumed to "
                "quote it. Omit `directory` and run with cwd=<folder> instead."
            )
        if self.model == "NEW":
            if not self.title:
                raise ValueError("MODEL NEW requires a title")
            parts = ["MODEL NEW"]
            if self.directory:
                parts[-1] += f" DIR {self.directory}"
            parts[-1] += f" {self.title}"
        elif self.model.upper() == "CURRENT":
            parts = ["MODEL CURRENT"]
        else:
            parts = [f"MODEL {self.model}"]
            if self.directory:
                parts[-1] += f" DIR {self.directory}"

        if self.geom is not None:
            parts.append(f"GEOM {self.geom}".rstrip())
        if self.loads is not None:
            parts.append(f"LOADS {self.loads}".rstrip())
        if self.solve:
            parts.append("SOLVE")
        for rep in self.reports:
            parts.append(f"REPORT {rep.report_file} {rep.output_file}")
        parts.append("END")
        return "\n".join(parts) + "\n"

    def write(self, path) -> None:
        Path(path).write_text(self.render(), encoding="ascii", newline="\r\n")


# --------------------------------------------------------------------------- #
# Running STBatch
#
# STBatch is a Windows GUI program ("The program returns to Windows mode and
# displays the progress", stbatch.chm): the process we start may return before
# the work is done, the solution can continue in other STRAP processes, and
# input errors are reported in message boxes that wait for the user. The
# runner therefore (1) waits for every STRAP process this run started,
# (2) judges success by the outputs the run file asked for, and (3) returns
# "stalled" when nothing progresses (no CPU time, no file changes) instead of
# hanging. It never kills STRAP processes by itself.
# --------------------------------------------------------------------------- #

#: Executables of a STRAP installation that a batch run may start.
STRAP_PROCESSES = frozenset({
    "stbatch.exe", "streport.exe", "sta.exe", "stg.exe", "outp.exe", "woutp.exe",
    "solve1.exe", "solve2.exe", "solve3.exe", "solve64.exe", "solv364.exe",
    "solveb.exe", "solvscr.exe", "weig.exe", "weig2.exe", "weig232.exe", "weig64.exe",
})

_RESULT_FILE = re.compile(r"^(RESLT|FORCE|ELRES|RESDB|DFRES)\d{3}\.DAT$", re.IGNORECASE)
#: Written only when the solution finishes. FORCEnnn/MATRXnnn appear as soon as
#: the stiffness matrix is assembled, also when the solution then fails.
_SOLVED_FILE = re.compile(r"^RESLT\d{3}\.DAT$", re.IGNORECASE)
_MATRIX_FILE = re.compile(r"^MATRX\d{3}\.DAT$", re.IGNORECASE)
#: Title of the solver's dialog with its warnings (ERRnnn.TMP).
_WARNINGS_BOX = "warning messages"

_CRASH_CODES = {0xC0000005: "access violation", 0xC00000FD: "stack overflow",
                0xC0000135: "a DLL was not found", 0xC0000142: "a DLL failed to start",
                0xC000013A: "interrupted", 0xC0000374: "heap corruption",
                0xC0000409: "stack buffer overrun / fail-fast"}


def crash_text(returncode: int | None) -> str | None:
    """Description of a Windows crash code (NTSTATUS error, 0xC.......), else
    None. STBatch's usual odd codes (e.g. 4360770) are not crashes."""
    if returncode is None:
        return None
    code = returncode & 0xFFFFFFFF
    if code >> 28 != 0xC:
        return None
    name = _CRASH_CODES.get(code)
    return f"0x{code:08X}" + (f", {name}" if name else "")


def read_error_file(path: Path, limit: int = 4000) -> str:
    """ERR*.LST text without STRAP's record padding (``\\x04`` + spaces per line)."""
    try:
        raw = path.read_text(encoding="latin-1", errors="replace")
    except OSError as exc:
        return f"<unreadable: {exc}>"
    lines = [ln.replace("\x04", "").rstrip() for ln in raw.splitlines()]
    return "\n".join(ln for ln in lines if ln.strip())[:limit]


@dataclass
class RunPlan:
    """What a run file asks for (used for pre-checks and to judge success)."""

    inputs: list[str]
    solve: bool
    report_outputs: list[str]
    prompting_reports: bool
    model: str = "CURRENT"          # NEW | CURRENT | model number
    model_dir: str | None = None    # MODEL ... DIR folder
    loads: bool = False             # a LOADS line (with or without file)


def _model_line(tok: list[str]) -> tuple[str, str | None]:
    """``MODEL NEW|CURRENT|n [DIR folder] ...`` -> (model, DIR folder)."""
    model = tok[1].upper() if len(tok) > 1 else "CURRENT"
    folder = None
    if len(tok) > 3 and tok[2].upper() == "DIR":
        folder = tok[3]
    return model, folder


def parse_run_file(text: str) -> RunPlan:
    inputs: list[str] = []
    outputs: list[str] = []
    solve = prompting = loads = False
    model, folder = "CURRENT", None
    for raw in text.splitlines():
        tok = raw.split()
        if not tok:
            continue
        cmd = tok[0].upper()
        if cmd == "MODEL":
            model, folder = _model_line(tok)
        elif cmd in ("GEOM", "LOADS") and len(tok) > 1:
            inputs.append(tok[1])
        if cmd == "LOADS":
            loads = True
        elif cmd == "SOLVE":
            solve = True
        elif cmd == "REPORT" and len(tok) > 1:
            inputs.append(tok[1])
            if len(tok) > 2 and not tok[2].startswith("*"):
                outputs.append(tok[2])
            else:
                prompting = True
    return RunPlan(inputs, solve, outputs, prompting, model, folder, loads)


def preflight(plan: RunPlan, directory: Path) -> list[str]:
    """Problems that would make STBatch stop with a message box or a dialog."""
    problems = [f"input file not found: {name}" for name in plan.inputs
                if not (directory / name).is_file() and not Path(name).is_file()]
    if plan.prompting_reports:
        problems.append("REPORT without a fixed output file name opens a file dialog; "
                        "give an output file name")
    if plan.model.isdigit():
        n = int(plan.model)
        home = Path(plan.model_dir) if plan.model_dir else directory
        if not (home / f"GEOM{n:03d}.DAT").is_file():
            problems.append(f"model {n}: GEOM{n:03d}.DAT not found in {home}. When copying a "
                            "model copy all its nnn files, or rebuild it with "
                            "strap_geoin_to_geometry + MODEL NEW.")
        elif plan.solve and not plan.loads and not (home / f"FORCE{n:03d}.DAT").is_file():
            problems.append(f"model {n}: SOLVE without LOADS needs FORCE{n:03d}.DAT (the solver "
                            "stops with IO-09). Add a 'LOADS' line to recalculate the loads, or "
                            "copy all the model's files.")
    return problems


def with_model_dir(text: str, folder: Path) -> str:
    """Rewrite a run file for STBatch started outside the model folder: the
    MODEL line gets ``DIR folder`` (documented: GEOM/LOADS files are then
    searched there) and REPORT file names become absolute paths."""
    if " " in str(folder):
        raise ValueError(f"model folder {folder} contains spaces; the run file cannot carry it")
    out = []
    for line in text.splitlines():
        tok = line.split()
        if tok and tok[0].upper() == "MODEL" and not (len(tok) > 2 and tok[2].upper() == "DIR"):
            kind = tok[1] if len(tok) > 1 else "CURRENT"
            line = " ".join(["MODEL", kind, "DIR", str(folder), *tok[2:]])
        elif tok and tok[0].upper() == "REPORT" and len(tok) > 2 and not tok[2].startswith("*"):
            names = [n if Path(n).is_absolute() else str(folder / n) for n in tok[1:3]]
            line = " ".join(["REPORT", *names, *tok[3:]])
        out.append(line)
    return "\n".join(out) + "\n"


#: Helper programs that STBatch starts and leaves running (seen live: autolog.exe);
#: they hold no model and do not make the solver wait.
HELPER_PROGRAMS = frozenset({"autolog.exe"})


def running_strap_programs(strap_dir: Path | None, include_helpers: bool = False) -> list[dict]:
    """Processes whose program file is in the STRAP install folder (read-only)."""
    if strap_dir is None:
        return []
    try:
        import psutil
    except ImportError:
        return []
    home = os.path.normcase(str(Path(strap_dir).resolve()))
    found = []
    for p in psutil.process_iter(["pid", "name", "exe"]):
        exe = p.info.get("exe")
        if exe and os.path.normcase(os.path.dirname(exe)) == home:
            name = p.info.get("name") or ""
            if include_helpers or name.lower() not in HELPER_PROGRAMS:
                found.append({"pid": p.info["pid"], "name": name})
    return found


def solve_checks(model: str, solve: bool, home: Path, strap_dir: Path | None,
                 clear_solver_backup: bool = False) -> tuple[list[str], list[str]]:
    """Conditions that make a batch solve wait for the user (STRAP 2023 manual).
    Returns (problems, actions taken)."""
    problems: list[str] = []
    actions: list[str] = []
    if not solve:
        return problems, actions
    running = running_strap_programs(strap_dir)
    if running:
        names = sorted({r["name"] for r in running})
        problems.append(f"STRAP programs are already running ({', '.join(names)}). Close STRAP "
                        "before a batch solve: with 'Multiple user support' off only one copy "
                        "of the program may run per user (manual 2.5.3.3), and the batch "
                        "solver then waits.")
    if model.isdigit():
        n = int(model)
        if not (home / "ZZMODEL.DIR").is_file():
            problems.append(f"ZZMODEL.DIR (the model list) is missing in {home}: models copied "
                            "by hand are not in the list. In STRAP use File > Add a file to "
                            "list, or Utilities > Recreate models list (manual 2.3.11).")
        backup = home / f"MATRX{n:03d}.DAT"
        results = home / f"RESLT{n:03d}.DAT"
        interrupted = backup.is_file() and (not results.is_file()
                                            or results.stat().st_mtime < backup.stat().st_mtime)
        if interrupted:          # a matrix kept by a finished solve ("Save matrix") is older than RESLT
            if clear_solver_backup:
                target = backup.with_name(backup.name + ".mcp-bak")
                if target.exists():
                    target.unlink()
                backup.rename(target)
                actions.append(f"{backup.name} (backup of an interrupted solution) renamed to "
                               f"{target.name}")
            else:
                problems.append(f"{backup.name} is a backup of an interrupted solution: STRAP "
                                "then offers 'Resume solution' and waits for an answer "
                                "(manual 5, Setup 'Backup time'). Solve once in STRAP, or "
                                "call again with clear_solver_backup=true to rename it.")
        note = large_model_note(home, n, strap_dir)
        if note:
            actions.append(note)
    return problems, actions


def nodes_no_ask(strap_dir: Path | None) -> int:
    """STRAP.INI [SOLVER] NodesNoAsk (default 3000): above this many nodes the
    solver asks a question before it solves (read as plain text, setup only)."""
    if strap_dir is not None:
        ini = Path(strap_dir) / "STRAP.INI"
        try:
            section = None
            for line in ini.read_text(errors="replace").splitlines():
                t = line.strip()
                if t.startswith("["):
                    section = t.strip("[]").upper()
                elif section == "SOLVER" and t.upper().startswith("NODESNOASK="):
                    return int(float(t.split("=", 1)[1]))
        except (OSError, ValueError):
            pass
    return 3000


def large_model_note(home: Path, model: int, strap_dir: Path | None) -> str | None:
    """A note when the model has more nodes than NodesNoAsk (counted from its GEOIN)."""
    geoin = home / f"GEOIN{model:03d}.DAT"
    if not geoin.is_file():
        return None
    from .geoin import expand_joints, read_geoin
    try:
        nodes, _ = expand_joints(read_geoin(geoin))
    except Exception:
        return None
    limit = nodes_no_ask(strap_dir)
    if len(nodes) > limit:
        return (f"note: about {len(nodes)} nodes, more than STRAP.INI [SOLVER] NodesNoAsk="
                f"{limit}: STRAP may open a 'Stiffness matrix' window (Save / Do not save, Regular / "
                "Iterative) and wait. If it does, press Solve in it on the STRAP computer, or "
                "raise NodesNoAsk (atir_ini_set) so it does not ask.")
    return None


def split_solve_and_reports(text: str) -> tuple[str, str | None]:
    """STBatch starts the report while the solver is still running (laptop: the
    report file appeared in the same second the solver started, without
    results). Split a run file into the part up to SOLVE and a second run with
    the REPORT lines that follow it. Returns (first, second-or-None); the
    second has a ``MODEL {model}`` placeholder filled in by the caller."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    words = [ln.split()[0].upper() for ln in lines]
    if "SOLVE" not in words:
        return text, None
    at = words.index("SOLVE")
    later = [ln for ln, w in zip(lines[at + 1:], words[at + 1:]) if w == "REPORT"]
    if not later:
        return text, None
    first = [ln for ln, w in zip(lines, words)
             if w != "END" and not (w == "REPORT" and ln in later)]
    return "\n".join(first + ["END"]) + "\n", "\n".join(["{model}"] + later + ["END"]) + "\n"


@dataclass
class RunResult:
    """Outcome of a STBatch invocation."""

    status: str                     # completed | failed | stalled | timeout | refused
    ok: bool
    returncode: int | None
    run_file: Path
    seconds: float = 0.0
    created_or_modified: list[str] = field(default_factory=list)
    fresh_errors: list[str] = field(default_factory=list)
    result_files: list[str] = field(default_factory=list)
    missing_outputs: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    still_running: list[dict] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    error_text: dict[str, str] = field(default_factory=dict)   # cleaned ERR*.LST
    phases: list[dict] = field(default_factory=list)           # solve run, report run
    processes_seen: list[dict] = field(default_factory=list)   # STRAP processes of this run
    ended_processes: list[dict] = field(default_factory=list)  # ended by the runner
    last_file_change_s: float | None = None                   # seconds after start
    windows: list[dict] = field(default_factory=list)          # captured before ending
    stall_kind: str | None = None             # message_box | waiting_for_input | busy
    timeline: list[dict] = field(default_factory=list)         # windows as they changed
    process_details: list[dict] = field(default_factory=list)  # at the stall, before ending
    host_messages: list[dict] = field(default_factory=list)    # solver host (experimental)
    command_line: list[str] = field(default_factory=list)
    solution_check: dict | None = None        # solutioncheck.check_solution, after a solve

    @property
    def outputs(self) -> list[str]:
        return self.created_or_modified

    def summary(self) -> dict[str, object]:
        crash = crash_text(self.returncode)
        return {
            "status": self.status,
            "ok": self.ok,
            "returncode": self.returncode,
            "returncode_note": (f"the program crashed ({crash})" if crash else "STBatch is a GUI "
                                "program; its return code is not a success signal"),
            "seconds": round(self.seconds, 1),
            "run_file": str(self.run_file),
            "created_or_modified": self.created_or_modified,
            "result_files": self.result_files,
            "solution_check": self.solution_check,
            "missing_outputs": self.missing_outputs,
            "fresh_errors": self.fresh_errors,
            "error_text": self.error_text,
            "problems": self.problems,
            "still_running": self.still_running,
            "phases": self.phases,
            "processes_seen": self.processes_seen,
            "ended_processes": self.ended_processes,
            "last_file_change_s": self.last_file_change_s,
            "stall_kind": self.stall_kind,
            "windows": self.windows,
            "timeline": self.timeline,
            "process_details": self.process_details,
        }


def _is_err(name: str) -> bool:
    return name.upper().startswith("ERR") and name.upper().endswith(".LST")


def _snapshot(directory: Path, exclude_name: str) -> dict[str, tuple[int, int]]:
    """filename -> (mtime_ns, size) for every file except ``exclude_name``."""
    snap: dict[str, tuple[int, int]] = {}
    try:
        for p in directory.iterdir():
            if p.is_file() and p.name != exclude_name:
                st = p.stat()
                snap[p.name] = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return snap


def list_processes(names: frozenset[str] = STRAP_PROCESSES) -> dict[int, tuple[str, float]]:
    """pid -> (image name, CPU seconds) for running processes with these names.

    Uses psutil when available, else plain ``tasklist`` (no CPU times; then a
    stall is detected from file activity alone). Only the process list is read.
    """
    try:
        import psutil
    except ImportError:
        return _tasklist(names)
    procs: dict[int, tuple[str, float]] = {}
    for p in psutil.process_iter(["name"]):          # names only: fast
        name = p.info.get("name") or ""
        if name.lower() not in names:
            continue
        try:
            cpu = p.cpu_times()                       # only for STRAP processes
            procs[p.pid] = (name, cpu.user + cpu.system)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            procs[p.pid] = (name, 0.0)
    return procs


def _tasklist(names: frozenset[str]) -> dict[int, tuple[str, float]]:
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                             text=True, errors="replace", timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    procs: dict[int, tuple[str, float]] = {}
    for row in csv.reader(io.StringIO(out or "")):
        if len(row) >= 2 and row[0].lower() in names:
            try:
                procs[int(row[1])] = (row[0], 0.0)
            except ValueError:
                continue
    return procs


def run_stbatch(
    run_file: Path,
    exe: Path,
    cwd: Path | None = None,
    timeout_s: int = 3600,
    idle_s: float = 180.0,
    settle_s: float = 3.0,
    poll_s: float = 2.0,
    watch: frozenset[str] = STRAP_PROCESSES,
    done_quiet_s: float = 15.0,
    end_processes: bool = True,
    launch_dir: Path | None = None,
    capture: bool = True,
    idle_quick_s: float = 30.0,
    msgbox_grace_s: float = 5.0,
    shot_every_s: float = 10.0,
    max_shots: int = 20,
    console: bool = False,
) -> RunResult:
    """Run ``stbatch <run_file>`` and decide when the job is over.

    Progress = files changing or the text of the run's windows changing (read
    on every poll). CPU alone is not progress, but idle CPU shortens the wait.
    With ``capture`` every new or changed window is recorded in ``timeline``
    with a screenshot (at most one per ``shot_every_s`` per window).

    Early decisions: a message box that stays ``msgbox_grace_s`` -> stalled
    (``message_box``); nothing changed for ``idle_quick_s`` while the
    processes use no CPU -> stalled (``waiting_for_input``); ``idle_s`` is the
    limit for processes that keep using CPU without writing anything.

    * completed - STBatch and every STRAP process it started have ended and
      the folder is quiet for ``settle_s``; or, with SOLVE, a fresh
      RESLTnnn.DAT exists and nothing has changed for ``done_quiet_s`` while
      the solver window is still open (it waits for a click). The processes
      this run started are then ended. The solver's own "Warning messages"
      box after the results counts as such a window.
    * failed - ended without the expected files, with STBatch crashed, or with
      results that are not usable (``solution_check``, see
      :mod:`strap_mcp.solutioncheck`).
    * stalled - nothing changed for ``idle_s`` without results; the
      processes this run started are ended (``end_processes``) so the next
      run is not blocked. ``processes_seen`` shows how far the solution got.

    Only processes that did not exist before this run are ever ended.
    ``launch_dir`` is the working folder of STBatch (default: the model
    folder); the STRAP folder is put first on PATH as when STBatch is typed at
    a command prompt. ``console=True`` starts it the way STBatch's help says
    ("display the MS-DOS prompt, type stbatch run_file"): through cmd.exe in a
    console window of its own, instead of detached with no console.
    """
    directory = cwd or run_file.parent
    plan = parse_run_file(run_file.read_text(errors="replace"))
    t0 = time.monotonic()
    problems = preflight(plan, directory)
    if problems:
        return RunResult("refused", False, None, run_file, problems=problems)

    if launch_dir is not None and Path(launch_dir) != Path(directory):
        try:
            run_file.write_text(with_model_dir(run_file.read_text(errors="replace"), directory),
                                encoding="ascii", newline="\r\n")
        except ValueError as exc:
            return RunResult("refused", False, None, run_file, problems=[str(exc)])
    before = _snapshot(directory, run_file.name)
    before_pids = set(list_processes(watch))
    env = dict(os.environ)
    env["PATH"] = str(Path(str(exe)).parent) + os.pathsep + env.get("PATH", "")
    if console and sys.platform == "win32":
        # A console of its own (never the MCP server's stdio, which is the protocol pipe).
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        proc = subprocess.Popen([comspec, "/c", str(exe), str(run_file)],
                                cwd=str(launch_dir or directory), env=env,
                                creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        # Detached from the MCP server's stdio (stdin is the MCP protocol pipe).
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen([str(exe), str(run_file)], cwd=str(launch_dir or directory),
                                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags)
    deadline = t0 + timeout_s
    status = "completed"
    last_change = time.monotonic()
    last_files: object = None
    returncode: int | None = None
    ours: dict[int, tuple[str, float]] = {}
    seen: dict[int, dict] = {}
    ended: list[dict] = []
    windows: list[dict] = []
    timeline: list[dict] = []
    last_win_key: object = None
    last_shot: dict[tuple, float] = {}
    shots = 0
    msgbox_since: float | None = None
    stall_kind: str | None = None
    cpu_total = cpu_at_change = 0.0
    notes: list[str] = []
    while True:
        time.sleep(poll_s)
        if returncode is None:
            returncode = proc.poll()
        now = time.monotonic()
        procs = list_processes(watch)
        ours = {pid: v for pid, v in procs.items() if pid not in before_pids and pid != proc.pid}
        for pid, (name, cpu) in ours.items():
            entry = seen.setdefault(pid, {"pid": pid, "name": name,
                                          "first_seen_s": round(now - t0, 1)})
            entry.update(last_seen_s=round(now - t0, 1), cpu_s=round(cpu, 1))
        LIVE_PIDS.clear()
        LIVE_PIDS.update({pid: name for pid, (name, _) in ours.items()})
        if returncode is None:
            LIVE_PIDS[proc.pid] = Path(str(exe)).name
        files = _snapshot(directory, run_file.name)
        cpu_total = sum(cpu for pid, (_, cpu) in procs.items() if pid in ours or pid == proc.pid)
        wins = list_windows(set(LIVE_PIDS)) if capture else []
        win_key = window_key(wins)
        if win_key != last_win_key and wins:
            shots += _record(wins, timeline, last_shot, now - t0, directory, run_file.stem,
                             shot_every_s, max_shots - shots)
        if files != last_files or win_key != last_win_key:
            last_files, last_win_key, last_change, cpu_at_change = files, win_key, now, cpu_total
        quiet = now - last_change
        boxes = [w for w in wins if is_message_box(w)]
        msgbox_since = (msgbox_since or now) if boxes else None
        if returncode is not None and not ours and quiet >= settle_s:
            break
        solved = plan.solve and any(_SOLVED_FILE.match(n) for n, st in files.items()
                                    if before.get(n) != st)
        warned = bool(boxes) and all((w.get("title") or "").strip().lower() == _WARNINGS_BOX
                                     for w in boxes)
        if solved and quiet >= (min(msgbox_grace_s, done_quiet_s) if warned else done_quiet_s):
            if ours or returncode is None:
                notes.append("results were written and the solver window stayed open; see "
                             "windows for its last screen"
                             + ("; the processes this run started were ended"
                                if end_processes else ""))
                if capture:
                    windows = capture_windows(set(LIVE_PIDS), directory, run_file.stem)
                if end_processes:
                    ended = _end_ours(watch, before_pids)
            break
        if now >= deadline:
            status = "timeout"
            break
        alive = bool(ours) or returncode is None
        if (alive and msgbox_since is not None and now - msgbox_since >= msgbox_grace_s
                and not (solved and warned)):
            status, stall_kind = "stalled", "message_box"
            break
        if alive and quiet >= idle_quick_s and cpu_total - cpu_at_change < 0.5:
            status, stall_kind = "stalled", "waiting_for_input"
            break
        if quiet >= idle_s:
            status = "stalled"
            break

    if status in ("stalled", "timeout") and (ours or returncode is None):
        if stall_kind is None:
            idle_cpu = cpu_total - cpu_at_change
            stall_kind = "waiting_for_input" if idle_cpu < 0.05 * max(quiet, 1.0) else "busy"
        if capture:
            windows = capture_windows(set(LIVE_PIDS), directory, run_file.stem)
        details = process_details(set(LIVE_PIDS))
        if end_processes:
            ended = _end_ours(watch, before_pids)
    else:
        details = []
    after = _snapshot(directory, run_file.name)
    changed = sorted(n for n, st in after.items() if before.get(n) != st)
    error_text = {n: read_error_file(directory / n) for n in changed if _is_err(n)}
    error_text = {n: t for n, t in error_text.items() if t}      # an empty ERR file is no error
    if status in ("stalled", "timeout"):
        error_text.update(window_text_summary(windows))
        stage = assembly_progress(windows)
        if stage and stage[0] == stage[1] and plan.solve:
            notes.append(f"the solver finished building the stiffness matrix ({stage[0]} of "
                         f"{stage[1]} d.o.f.) and then stopped: the decomposition never "
                         "started and no results (RESLTnnn.DAT) were written. The model "
                         "is NOT solved.")
    fresh_errors = list(error_text)
    results = [n for n in changed if _RESULT_FILE.match(n)]
    missing = [n for n in plan.report_outputs if n not in changed]
    if plan.solve and not any(_SOLVED_FILE.match(n) for n in changed):
        missing.append("solution results (RESLTnnn.DAT)")
        if any(_MATRIX_FILE.match(n) for n in changed):
            notes.append("the stiffness matrix was assembled (MATRXnnn.DAT) but the solution did "
                         "not finish (no RESLTnnn.DAT). Common causes: unstable model (a REPLACE "
                         "file without 'MODEL GRID' is a SPACE model, missing supports or "
                         "properties); see processes_seen for which solver stages ran, and "
                         "error_text.")
    solution = None
    solved_files = [n for n in changed if _SOLVED_FILE.match(n)]
    if plan.solve and solved_files:
        solution = check_solution(directory, int(solved_files[-1][5:8]),
                                  total_dof(windows + timeline), set(changed))
        remark = explain(solution)
        if remark:
            notes.insert(0, remark)
    crash = crash_text(returncode)
    if crash:
        notes.insert(0, f"{Path(str(exe)).name} crashed ({crash}); files it wrote may be incomplete")
    if status == "stalled":
        why = {"message_box": "a STRAP message box is waiting for a click (text in windows "
                              "and error_text)",
               "waiting_for_input": "the STRAP processes were idle (almost no CPU): waiting "
                                    "for input or stuck",
               }.get(stall_kind or "", "the STRAP processes kept using CPU without writing "
                                       "anything")
        got = "after writing results" if solved_files else "and no results"
        notes.insert(0, f"stopped after {quiet:.0f} s without progress {got}; "
                        f"{why}. "
                        "See windows (title, text, screenshot) for what was on screen. "
                        + ("The processes this run started were ended." if ended else
                           "The processes were left open."))
    elif status == "timeout":
        notes.insert(0, f"not finished after {timeout_s} s"
                        + ("; the processes this run started were ended" if ended else ""))
    if ended:                                  # normally none: whatever survived the ending
        ours = {pid: v for pid, v in list_processes(watch).items() if pid not in before_pids}
    running = [{"pid": pid, "name": name} for pid, (name, _) in ours.items()]
    if returncode is None and not ended:
        running.append({"pid": proc.pid, "name": Path(str(exe)).name})
    unusable = solution is not None and solution["status"] == "invalid"
    ok = (status == "completed" and not fresh_errors and not missing and not crash
          and not unusable)
    if status == "completed" and not ok:
        status = "failed"
    result = RunResult(status, ok, returncode, run_file, time.monotonic() - t0, changed,
                       fresh_errors, results, missing, notes, running, "", "", error_text)
    result.processes_seen = sorted(seen.values(), key=lambda e: e["first_seen_s"])
    result.ended_processes = ended
    result.last_file_change_s = round(last_change - t0, 1)
    result.windows = windows
    result.stall_kind = stall_kind
    result.timeline = timeline
    result.process_details = details
    result.solution_check = solution
    return result


def _record(wins: list[dict], timeline: list[dict], last_shot: dict[tuple, float], t: float,
            folder: Path, stem: str, every_s: float, shots_left: int) -> int:
    """Append new or changed windows to ``timeline`` with a screenshot (at most
    one per ``every_s`` per window); returns the number of screenshots taken."""
    taken = 0
    latest: dict[tuple, tuple] = {}
    for e in timeline:
        latest[(e.get("pid"), e.get("class"))] = (e.get("title"), tuple(e.get("texts", [])))
    for i, w in enumerate(wins):
        ident = (w.get("pid"), w.get("class"))
        state = (w.get("title"), tuple(w.get("texts", [])))
        if latest.get(ident) == state:
            continue
        rec = {"t_s": round(t, 1), **public(w)}
        if taken < shots_left and t - last_shot.get(ident, -1e9) >= every_s:
            shot = screenshot(w, folder / f"{stem}_t{int(t):04d}s_w{i + 1}.png")
            if shot:
                rec["screenshot"] = shot
                rec["screenshot_method"] = w.get("screenshot_method")
                last_shot[ident] = t
                taken += 1
        timeline.append(rec)
    return taken


def assembly_progress(windows: list[dict]) -> tuple[int, int] | None:
    """(done, total) from a solver window's "Creating matrix d.o.f N out of M"."""
    for w in windows:
        texts = [t.strip() for t in w.get("texts", [])]
        for i, t in enumerate(texts):
            if t.lower().startswith("creating matrix") and i + 3 < len(texts):
                try:
                    return int(texts[i + 1]), int(texts[i + 3])
                except ValueError:
                    return None
    return None


def process_details(pids: set[int]) -> list[dict]:
    """How the run's processes were started and what they hold: command line,
    working folder, status, threads, open files, and whether the parent is
    still alive. Read-only (psutil); fields that cannot be read are skipped."""
    try:
        import psutil
    except ImportError:
        return []
    out = []
    for pid in sorted(pids):
        try:
            p = psutil.Process(pid)
        except psutil.Error:
            continue
        info: dict = {"pid": pid}
        for key, call in (("name", p.name), ("exe", p.exe), ("cmdline", p.cmdline),
                          ("cwd", p.cwd), ("status", p.status), ("threads", p.num_threads),
                          ("parent_pid", p.ppid)):
            try:
                info[key] = call()
            except (psutil.Error, OSError):
                pass
        try:
            info["open_files"] = sorted(f.path for f in p.open_files())[:50]
        except (psutil.Error, OSError):
            pass
        if "parent_pid" in info:
            info["parent_alive"] = psutil.pid_exists(info["parent_pid"])
        out.append(info)
    return out


def _end_ours(watch: frozenset[str], before_pids: set[int], clean_checks: int = 3,
              max_checks: int = 10) -> list[dict]:
    """End the processes of the current run, then look again: a solver being
    ended can still start its successor (seen: solve2.exe leaving an outp.exe
    that blocked the next run). Only processes that did not exist before the
    run are touched."""
    ended = stop_live()
    done = {e["pid"] for e in ended}
    clean = 0
    for _ in range(max_checks):
        time.sleep(0.3)
        late = {pid: name for pid, (name, _) in list_processes(watch).items()
                if pid not in before_pids and pid not in done}
        if not late:
            clean += 1
            if clean >= clean_checks:
                break
            continue
        clean = 0
        LIVE_PIDS.update(late)
        for entry in stop_live():
            entry.setdefault("note", "started while the run was being ended")
            ended.append(entry)
            done.add(entry["pid"])
    return ended


#: STRAP processes started by the run in progress (pid -> name); used by
#: :func:`stop_live` when the user asks to stop a job. Nothing else is touched.
LIVE_PIDS: dict[int, str] = {}


def stop_live() -> list[dict]:
    """End the processes the current run started (taskkill /T /F per pid).
    Only called on an explicit request; runs never kill anything by themselves."""
    stopped = []
    for pid, name in list(LIVE_PIDS.items()):
        if not _alive(pid):
            stopped.append({"pid": pid, "name": name, "stopped": True, "note": "already ended"})
            continue
        done = subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                              capture_output=True, text=True, errors="replace")
        for _ in range(20):                    # termination is asynchronous
            if not _alive(pid):
                break
            time.sleep(0.1)
        entry = {"pid": pid, "name": name,
                 "stopped": done.returncode == 0 or not _alive(pid)}
        if not entry["stopped"]:
            entry["note"] = (done.stderr or done.stdout).strip()
        stopped.append(entry)
    LIVE_PIDS.clear()
    return stopped


def _alive(pid: int) -> bool:
    try:
        import psutil
    except ImportError:
        return pid in _tasklist(frozenset(n for n in LIVE_PIDS.values()))
    return psutil.pid_exists(pid)


def _geom_models(folder: Path) -> set[int]:
    try:
        return {int(p.stem[4:]) for p in folder.iterdir() if p.is_file()
                and p.suffix.upper() == ".DAT" and p.stem.upper().startswith("GEOM")
                and p.stem[4:].isdigit()}
    except OSError:
        return set()


def split_build(text: str) -> str | None:
    """The run file without SOLVE and the REPORT lines after it, or None when
    nothing is left to build (only the MODEL line)."""
    kept, solve = [], False
    for line in text.splitlines():
        word = line.split()[0].upper() if line.split() else ""
        if word == "SOLVE":
            solve = True
        elif word and word != "END" and not (solve and word == "REPORT"):
            kept.append(line)
    if all(ln.split()[0].upper() == "MODEL" for ln in kept):
        return None
    return "\n".join([*kept, "END"]) + "\n"


def _solve_like_gui(run_file: Path, text: str, plan: RunPlan, solve1: Path, exe: Path,
                    cwd: Path | None, runner: dict) -> RunResult:
    """Build with STBatch (no SOLVE), then ``SOLVE1 MODELnnn`` as the STRAP GUI does.
    STBatch's own SOLVE stops after the matrix assembly on a real install."""
    from .solvehost import solve_hosted

    directory = cwd or run_file.parent
    home = Path(plan.model_dir) if plan.model_dir else directory
    problems = preflight(plan, directory)
    if problems:
        return RunResult("refused", False, None, run_file, problems=problems)
    before = _geom_models(home)
    phases: list[dict] = []
    changed: list[str] = []
    seconds = 0.0
    build = split_build(text)
    if build:
        path = run_file.with_name(f"{run_file.stem}_build.dat")
        path.write_text(build, encoding="ascii", newline="\r\n")
        a = run_stbatch(path, exe, cwd=cwd, **runner)
        phases.append({"run_file": str(path), "status": a.status, "seconds": round(a.seconds, 1)})
        if not a.ok:
            a.phases, a.run_file = phases, run_file
            a.problems.append("the model was not built, so it was not solved")
            return a
        changed, seconds = a.created_or_modified, a.seconds
    models = _geom_models(home)
    if plan.model.isdigit():
        number = int(plan.model)
    else:
        candidates = models - before if plan.model == "NEW" else models
        if len(candidates) != 1:
            return RunResult("failed", False, None, run_file, seconds, changed, phases=phases,
                             problems=[f"cannot tell which model number MODEL {plan.model} is "
                                       f"(models in the folder: {sorted(models)}); solve it "
                                       "with 'MODEL <number>' + 'SOLVE'"])
        number = candidates.pop()
    idle = float(runner.get("idle_s", 180.0))
    options = {"idle_quick_s": idle} if large_model_note(home, number, solve1.parent) else {}
    r = solve_hosted(number, home, solve1, timeout_s=runner.get("timeout_s", 3600), idle_s=idle,
                     end_processes=runner.get("end_processes", True),
                     capture=runner.get("capture", True), **options)
    phases.append({"command_line": r.command_line, "status": r.status,
                   "seconds": round(r.seconds, 1)})
    r.run_file, r.phases = run_file, phases
    r.seconds += seconds
    r.created_or_modified = sorted(set(changed) | set(r.created_or_modified))
    return r


def _find_solve1(exe: Path) -> Path | None:
    if sys.platform != "win32" or not exe.parent.is_dir():
        return None
    return next((p for p in exe.parent.iterdir() if p.name.lower() == "solve1.exe"), None)


def run_solve_then_reports(run_file: Path, exe: Path, cwd: Path | None = None,
                           **runner) -> RunResult:
    """Run a run file. With SOLVE and SOLVE1.EXE in the STRAP folder, the model is
    built by STBatch and solved like the GUI does (:func:`_solve_like_gui`);
    without SOLVE1, STBatch solves. When REPORT lines follow SOLVE, run them as a second
    STBatch call after the whole solution has finished (see
    :func:`split_solve_and_reports`). Otherwise the same as :func:`run_stbatch`."""
    directory = cwd or run_file.parent
    text = run_file.read_text(errors="replace")
    first, second = split_solve_and_reports(text)
    plan = parse_run_file(text)
    solve1 = _find_solve1(exe) if plan.solve else None
    if second is None:
        if solve1:
            return _solve_like_gui(run_file, text, plan, solve1, exe, cwd, runner)
        return run_stbatch(run_file, exe, cwd=cwd, **runner)
    problems = preflight(plan, directory)
    if problems:
        return RunResult("refused", False, None, run_file, problems=problems)

    home = Path(plan.model_dir) if plan.model_dir else directory
    before = _geom_models(home)
    solve_path = run_file.with_name(f"{run_file.stem}_solve.dat")
    solve_path.write_text(first, encoding="ascii", newline="\r\n")
    if solve1:
        a = _solve_like_gui(solve_path, first, parse_run_file(first), solve1, exe, cwd, runner)
        phase_a = a.phases
    else:
        a = run_stbatch(solve_path, exe, cwd=cwd, **runner)
        phase_a = [{"run_file": str(solve_path), "status": a.status,
                    "seconds": round(a.seconds, 1)}]
    if not a.ok:
        a.phases = phase_a
        a.missing_outputs += [o for o in plan.report_outputs if o not in a.missing_outputs]
        unusable = a.solution_check and a.solution_check["status"] == "invalid"
        a.problems.append("reports were not run: the solve "
                          + ("gave no usable results" if unusable else "did not complete"))
        a.run_file = run_file
        return a

    if plan.model == "NEW":
        new = sorted(_geom_models(home) - before)
        model = str(new[-1]) if new else "CURRENT"
    else:
        model = plan.model
    line = f"MODEL {model}"
    if plan.model_dir and model != "CURRENT":
        line += f" DIR {plan.model_dir}"
    report_path = run_file.with_name(f"{run_file.stem}_report.dat")
    report_path.write_text(second.replace("{model}", line), encoding="ascii", newline="\r\n")
    b = run_stbatch(report_path, exe, cwd=cwd, **runner)
    return RunResult(
        b.status, b.ok, b.returncode, run_file, a.seconds + b.seconds,
        sorted(set(a.created_or_modified) | set(b.created_or_modified)),
        a.fresh_errors + [e for e in b.fresh_errors if e not in a.fresh_errors],
        a.result_files, b.missing_outputs, a.problems + b.problems, b.still_running,
        error_text={**a.error_text, **b.error_text},
        phases=[*phase_a, {"run_file": str(report_path), "status": b.status,
                          "seconds": round(b.seconds, 1)}],
        solution_check=a.solution_check)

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
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path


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


def parse_run_file(text: str) -> RunPlan:
    inputs: list[str] = []
    outputs: list[str] = []
    solve = prompting = False
    for raw in text.splitlines():
        tok = raw.split()
        if not tok:
            continue
        cmd = tok[0].upper()
        if cmd in ("GEOM", "LOADS") and len(tok) > 1:
            inputs.append(tok[1])
        elif cmd == "SOLVE":
            solve = True
        elif cmd == "REPORT" and len(tok) > 1:
            inputs.append(tok[1])
            if len(tok) > 2 and not tok[2].startswith("*"):
                outputs.append(tok[2])
            else:
                prompting = True
    return RunPlan(inputs, solve, outputs, prompting)


def preflight(plan: RunPlan, directory: Path) -> list[str]:
    """Problems that would make STBatch stop with a message box or a dialog."""
    problems = [f"input file not found: {name}" for name in plan.inputs
                if not (directory / name).is_file() and not Path(name).is_file()]
    if plan.prompting_reports:
        problems.append("REPORT without a fixed output file name opens a file dialog; "
                        "give an output file name")
    return problems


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

    @property
    def outputs(self) -> list[str]:
        return self.created_or_modified

    def summary(self) -> dict[str, object]:
        return {
            "status": self.status,
            "ok": self.ok,
            "returncode": self.returncode,
            "returncode_note": "STBatch is a GUI program; its return code is not a success signal",
            "seconds": round(self.seconds, 1),
            "run_file": str(self.run_file),
            "created_or_modified": self.created_or_modified,
            "result_files": self.result_files,
            "missing_outputs": self.missing_outputs,
            "fresh_errors": self.fresh_errors,
            "error_text": self.error_text,
            "problems": self.problems,
            "still_running": self.still_running,
            "stdout_tail": self.stdout[-2000:],
            "stderr_tail": self.stderr[-2000:],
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
) -> RunResult:
    """Run ``stbatch <run_file>`` and wait until the whole job has finished.

    Finished = STBatch returned, every STRAP process started by this run has
    ended, and the folder has been quiet for ``settle_s``. ``stalled`` = those
    processes still exist but neither CPU time nor files changed for
    ``idle_s`` (usually a message box waiting for the user). ``ok`` requires no
    fresh ERR*.LST, every REPORT output present and, with SOLVE, fresh result
    files.
    """
    directory = cwd or run_file.parent
    plan = parse_run_file(run_file.read_text(errors="replace"))
    t0 = time.monotonic()
    problems = preflight(plan, directory)
    if problems:
        return RunResult("refused", False, None, run_file, problems=problems)

    before = _snapshot(directory, run_file.name)
    before_pids = set(list_processes(watch))
    # Fully detached from the MCP server's stdio: when run under an MCP client,
    # stdin is the protocol pipe. An inherited stdin/stdout lets STBatch or the
    # solver it starts block on that pipe (seen: solver frozen at "Creating
    # matrix d.o.f N out of N"). STBatch is a GUI program and prints nothing.
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen([str(exe), str(run_file)], cwd=str(directory),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags)
    deadline = t0 + timeout_s
    status = "completed"
    last_change = time.monotonic()
    last_state: object = None
    stdout = stderr = ""
    returncode: int | None = None
    ours: dict[int, tuple[str, float]] = {}
    while True:
        time.sleep(poll_s)
        if returncode is None:
            returncode = proc.poll()
        now = time.monotonic()
        ours = {pid: v for pid, v in list_processes(watch).items()
                if pid not in before_pids and pid != proc.pid}
        state = (_snapshot(directory, run_file.name), returncode,
                 sorted((pid, cpu) for pid, (_, cpu) in ours.items()))
        if state != last_state:
            last_state, last_change = state, now
        if returncode is not None and not ours and now - last_change >= settle_s:
            break
        if now >= deadline:
            status = "timeout"
            break
        if now - last_change >= idle_s:
            status = "stalled"
            break

    after = _snapshot(directory, run_file.name)
    changed = sorted(n for n, st in after.items() if before.get(n) != st)
    error_text = {n: read_error_file(directory / n) for n in changed if _is_err(n)}
    error_text = {n: t for n, t in error_text.items() if t}      # an empty ERR file is no error
    fresh_errors = list(error_text)
    results = [n for n in changed if _RESULT_FILE.match(n)]
    missing = [n for n in plan.report_outputs if n not in changed]
    notes: list[str] = []
    if plan.solve and not any(_SOLVED_FILE.match(n) for n in changed):
        missing.append("solution results (RESLTnnn.DAT)")
        if any(_MATRIX_FILE.match(n) for n in changed) and status == "completed":
            notes.append("the stiffness matrix was assembled (MATRXnnn.DAT) but the solution did "
                         "not finish: usually an unstable model - wrong model type (a REPLACE "
                         "file without 'MODEL GRID' is a SPACE model), missing supports or "
                         "missing/rejected properties. See error_text.")
    running = [{"pid": pid, "name": name} for pid, (name, _) in ours.items()]
    if returncode is None:
        running.append({"pid": proc.pid, "name": Path(str(exe)).name})
    if status == "stalled":
        notes.append("STRAP processes are still open but nothing has changed for "
                     f"{idle_s:g} s - STBatch is probably showing a message box, or the solver "
                     "window is frozen. Check the screen; the error text is usually also in "
                     "ERR*.LST. The processes were left open.")
    elif status == "timeout":
        notes.append(f"not finished after {timeout_s} s; processes were left running")
    ok = status == "completed" and not fresh_errors and not missing
    if status == "completed" and not ok:
        status = "failed"
    return RunResult(status, ok, returncode, run_file, time.monotonic() - t0, changed,
                     fresh_errors, results, missing, notes, running, stdout or "", stderr or "",
                     error_text)

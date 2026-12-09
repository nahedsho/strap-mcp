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

import subprocess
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


@dataclass
class RunResult:
    """Outcome of a STBatch invocation."""

    returncode: int
    stdout: str
    stderr: str
    run_file: Path
    outputs: list[Path] = field(default_factory=list)   # files created/modified
    fresh_errors: list[str] = field(default_factory=list)  # ERR*.LST written by this run
    ok: bool = False

    def summary(self) -> dict[str, object]:
        return {
            "returncode": self.returncode,
            "ok": self.ok,
            "run_file": str(self.run_file),
            "outputs": [str(p) for p in self.outputs],
            "fresh_errors": self.fresh_errors,
            "stdout_tail": self.stdout[-2000:],
            "stderr_tail": self.stderr[-2000:],
        }


def _is_err(name: str) -> bool:
    return name.upper().startswith("ERR") and name.upper().endswith(".LST")


def _snapshot(directory: Path, exclude_name: str) -> dict[str, int]:
    """Map filename -> mtime_ns for every file except ``exclude_name``."""
    snap: dict[str, int] = {}
    try:
        for p in directory.iterdir():
            if p.is_file() and p.name != exclude_name:
                snap[p.name] = p.stat().st_mtime_ns
    except OSError:
        pass
    return snap


def run_stbatch(
    run_file: Path,
    exe: Path,
    cwd: Path | None = None,
    timeout_s: int = 3600,
) -> RunResult:
    """Execute ``stbatch <run_file>`` and collect the result.

    STBatch is launched synchronously (no GUI). ``cwd`` should be the model
    working folder so relative file references in the run file resolve.

    Success is **not** judged by the exit code alone (which is unverified):
    ``ok`` is True only if the run wrote at least one file and produced no
    *fresh* ``ERR*.LST`` files (errors from earlier runs do not count).
    """
    directory = cwd or run_file.parent
    before = _snapshot(directory, run_file.name)

    cmd = [str(exe), str(run_file)]
    proc = subprocess.run(
        cmd,
        cwd=str(directory),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )

    after = _snapshot(directory, run_file.name)
    changed = [name for name, mt in after.items() if before.get(name) != mt]
    fresh_errors = [name for name in changed if _is_err(name)]
    outputs = [directory / name for name in changed if not _is_err(name)]

    # Exit code is reported but not trusted; success = produced output + no errors.
    ok = (not fresh_errors) and bool(outputs)

    return RunResult(
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        run_file=run_file,
        outputs=outputs,
        fresh_errors=fresh_errors,
        ok=ok,
    )

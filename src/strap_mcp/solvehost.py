"""Start the STRAP solver from the MCP.

The STRAP GUI starts a solution as ``SOLVE1 MODELnnn`` in the model folder
(process list of a licensed STRAP 2025, 24/12/2026, see :mod:`strap_mcp.solvewatch`).
SOLVE1 starts the progress window (``SOLVSCR MODELnnn HWND<its own window>``) and
then ``SOLVE2 MODELnnn``, which writes the results and opens OUTP (Results).
Started the same way from here, the solution finishes. This is the default.

The older attempt, kept for comparison, starts SOLVSCR itself:

Seen on a licensed install (process_details): STBatch starts the solver as
``SOLVSCR.EXE MODELnnn HWND<handle>`` where the handle is STBatch's own
window, and STBatch exits right away. The solver then builds the stiffness
matrix and waits forever (no CPU, no files) - with its parent window gone.
From the STRAP GUI, whose main window stays open, the same model solves.

:func:`solve_hosted` keeps a hidden window of our own alive for the whole
solution, starts the solver with that handle, and records every message the
solver sends to it (``messages``). Nothing is clicked or typed; the solver
does all its own checks. Windows only.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .solutioncheck import check_solution, explain, total_dof
from .stbatch import (
    _SOLVED_FILE,
    LIVE_PIDS,
    RunResult,
    _end_ours,
    _snapshot,
    crash_text,
    list_processes,
    process_details,
    read_error_file,
)
from .wincapture import capture_windows, window_text_summary

WM_COPYDATA = 0x004A
_KEEP_MESSAGES = 200


def default_args(solver: Path) -> list[str]:
    """SOLVE1 takes the model only; SOLVSCR also needs its parent's window."""
    if solver.name.lower().startswith("solvscr"):
        return ["MODEL{model:03d}", "HWND{hwnd}"]
    return ["MODEL{model:03d}"]


def find_solver(strap_dir: Path, name: str = "solve1.exe") -> Path | None:
    """The solver program in the STRAP folder (case-insensitive name).

    ``solve1.exe`` is what the STRAP GUI starts; ``solvscr.exe`` is only the
    progress window (see the module docstring)."""
    for p in strap_dir.iterdir():
        if p.name.lower() == name.lower():
            return p
    return None


def registered_message_name(msg: int) -> str | None:
    """Name of a registered window message (0xC000-0xFFFF). Registered messages
    share the atom table with clipboard formats, so GetClipboardFormatNameW
    returns the string the sender registered."""
    if sys.platform != "win32":
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(256)
    n = ctypes.windll.user32.GetClipboardFormatNameW(msg, buf, 256)
    return buf.value if n else None


class HostWindow:
    """A hidden top-level window with its own message loop (own thread)."""

    def __init__(self) -> None:
        self.hwnd: int | None = None
        self.messages: list[dict] = []
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="strap-solver-host", daemon=True)
        self._t0 = time.monotonic()
        self._thread_id = 0

    def start(self) -> int:
        self._thread.start()
        if not self._ready.wait(10) or not self.hwnd:
            raise RuntimeError("could not create the host window")
        return self.hwnd

    def close(self) -> None:
        import ctypes
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT
        self._thread.join(5)

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        lresult = ctypes.c_ssize_t
        wndproc_t = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM)
        user32.DefWindowProcW.restype = lresult
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                          wintypes.LPARAM]

        class COPYDATASTRUCT(ctypes.Structure):
            _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wintypes.DWORD),
                        ("lpData", ctypes.c_void_p)]

        def proc(hwnd, msg, wparam, lparam):
            if msg >= 0x0400 or msg == WM_COPYDATA:          # WM_USER+ and WM_COPYDATA only
                entry = {"t_s": round(time.monotonic() - self._t0, 2), "msg": hex(msg),
                         "wparam": int(wparam or 0), "lparam": int(lparam or 0)}
                if 0xC000 <= msg <= 0xFFFF:                   # RegisterWindowMessage range
                    entry["name"] = registered_message_name(msg)
                if msg == WM_COPYDATA and lparam:
                    cds = COPYDATASTRUCT.from_address(lparam)
                    data = ctypes.string_at(cds.lpData, min(cds.cbData, 2000)) if cds.lpData else b""
                    entry["copydata"] = {"dwData": int(cds.dwData),
                                         "text": data.decode("latin-1", "replace")}
                if len(self.messages) < _KEEP_MESSAGES:
                    self.messages.append(entry)
                if msg == WM_COPYDATA:
                    return 1
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc = wndproc_t(proc)                          # keep a reference

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", wndproc_t),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        hinst = kernel32.GetModuleHandleW(None)
        cls = f"strap_mcp_solver_host_{os.getpid()}"
        wc = WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName=cls)
        user32.RegisterClassW(ctypes.byref(wc))
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                           wintypes.HINSTANCE, wintypes.LPVOID]
        self.hwnd = user32.CreateWindowExW(0, cls, "strap-mcp solver host", 0, 0, 0, 0, 0,
                                           None, None, hinst, None)
        self._thread_id = kernel32.GetCurrentThreadId()
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.DestroyWindow(self.hwnd)


def solve_hosted(model: int, folder: Path, solver: Path, timeout_s: float = 3600,
                 idle_s: float = 180.0, idle_quick_s: float = 30.0, done_quiet_s: float = 10.0,
                 poll_s: float = 2.0, end_processes: bool = True, capture: bool = True,
                 extra_watch: frozenset[str] = frozenset(),
                 args: list[str] | None = None) -> RunResult:
    """Start ``solver`` for model nnn in ``folder`` and wait for the solution (fresh
    RESLTnnn.DAT and a quiet folder, or the solver exiting). The Results program
    (OUTP) that the solver opens at the end is ended: it would block the next run."""
    run_tag = folder / f"MODEL{model:03d}"
    problems = []
    if sys.platform != "win32":
        problems.append("the solver host needs Windows")
    for name in (f"GEOM{model:03d}.DAT", f"FORCE{model:03d}.DAT"):
        if not (folder / name).is_file():
            problems.append(f"{name} not found in {folder}: build the model with geometry and "
                            "loads first (strap_run: MODEL NEW + GEOM + LOADS, no SOLVE)")
    if problems:
        return RunResult("refused", False, None, run_tag, problems=problems)

    host = HostWindow()
    hwnd = host.start()
    watch = frozenset({"solvscr.exe", "solve1.exe", "solve2.exe", "solve3.exe", "solve64.exe",
                       "solv364.exe", "solveb.exe", "outp.exe"}) | extra_watch
    before = _snapshot(folder, "")
    before_pids = set(list_processes(watch))
    env = dict(os.environ)
    env["PATH"] = str(solver.parent) + os.pathsep + env.get("PATH", "")
    t0 = time.monotonic()
    argv = [a.format(model=model, hwnd=hwnd) for a in (args or default_args(solver))]
    proc = subprocess.Popen([str(solver), *argv], cwd=str(folder),
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    status, stall_kind = "completed", None
    last_files, last_change, cpu_at_change = None, t0, 0.0
    seen: dict[int, dict] = {}
    windows: list[dict] = []
    details: list[dict] = []
    ended: list[dict] = []
    notes: list[str] = []
    try:
        while True:
            time.sleep(poll_s)
            now = time.monotonic()
            returncode = proc.poll()
            procs = list_processes(watch)
            ours = {pid: v for pid, v in procs.items() if pid not in before_pids}
            for pid, (name, cpu) in ours.items():
                e = seen.setdefault(pid, {"pid": pid, "name": name,
                                          "first_seen_s": round(now - t0, 1)})
                e.update(last_seen_s=round(now - t0, 1), cpu_s=round(cpu, 1))
            LIVE_PIDS.clear()
            LIVE_PIDS.update({pid: name for pid, (name, _) in ours.items()})
            if returncode is None:
                LIVE_PIDS[proc.pid] = solver.name
            cpu_total = sum(cpu for _, cpu in ours.values())
            files = _snapshot(folder, "")
            if files != last_files or len(host.messages) != getattr(host, "_seen_n", -1):
                host._seen_n = len(host.messages)
                last_files, last_change, cpu_at_change = files, now, cpu_total
            quiet = now - last_change
            solved = any(_SOLVED_FILE.match(n) for n, st in files.items() if before.get(n) != st)
            if returncode is not None and not ours and quiet >= 2:
                break
            only_viewer = bool(ours) and all(n.lower() == "outp.exe" for n, _ in ours.values())
            if solved and only_viewer and quiet >= 2:
                if end_processes:
                    ended = _end_ours(watch, before_pids)
                break
            if solved and quiet >= done_quiet_s:
                if ours or returncode is None:
                    notes.append("results written; the solver window stayed open and was ended")
                    if capture:
                        windows = capture_windows(set(LIVE_PIDS), folder, "hosted")
                    if end_processes:
                        ended = _end_ours(watch, before_pids)
                break
            if now - t0 >= timeout_s:
                status = "timeout"
                break
            if quiet >= idle_quick_s and cpu_total - cpu_at_change < 0.5:
                status, stall_kind = "stalled", "waiting_for_input"
                break
            if quiet >= idle_s:
                status, stall_kind = "stalled", "busy"
                break
        if status != "completed":
            if capture:
                windows = capture_windows(set(LIVE_PIDS), folder, "hosted")
            details = process_details(set(LIVE_PIDS))
            if end_processes:
                ended = _end_ours(watch, before_pids)
    finally:
        host.close()

    after = _snapshot(folder, "")
    changed = sorted(n for n, st in after.items() if before.get(n) != st)
    error_text = {n: read_error_file(folder / n) for n in changed
                  if n.upper().startswith("ERR") and n.upper().endswith(".LST")}
    error_text = {n: t for n, t in error_text.items() if t}
    error_text.update(window_text_summary(windows) if status != "completed" else {})
    results = [n for n in changed if _SOLVED_FILE.match(n)]
    missing = [] if results else [f"solution results (RESLT{model:03d}.DAT)"]
    solution = None
    if results:
        solution = check_solution(folder, model, total_dof(windows), set(changed))
        remark = explain(solution)
        if remark:
            notes.insert(0, remark)
    crash = crash_text(proc.returncode)
    if crash:
        notes.insert(0, f"{solver.name} crashed ({crash}); files it wrote may be incomplete")
    ok = (status == "completed" and solution is not None and solution["status"] != "invalid"
          and not error_text and not crash)
    if status == "completed" and not ok:
        status = "failed"
    if status == "stalled":
        notes.insert(0, f"no progress for {quiet:.0f} s although the host window stayed open "
                        f"({len(host.messages)} messages received from the solver)")
    result = RunResult(status, ok, proc.returncode, run_tag, time.monotonic() - t0, changed,
                       list(error_text), results, missing, notes, [], "", "", error_text)
    result.processes_seen = sorted(seen.values(), key=lambda e: e["first_seen_s"])
    result.ended_processes = ended
    result.windows = windows
    result.process_details = details
    result.stall_kind = stall_kind
    result.host_messages = host.messages
    result.solution_check = solution
    result.command_line = [solver.name, *argv]
    return result

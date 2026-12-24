"""Watch the solver processes while the user solves in the STRAP GUI (read-only).

Seen on a licensed STRAP 2025 install (24/12/2026) while solving from the menu::

    FILW -> SOLVE1 MODEL001 -> SOLVSCR MODEL001 HWND<n>   (progress window)
                            -> SOLVE2 MODEL001 -> OUTP MODEL001   (Results)

STBatch's SOLVE starts SOLVSCR without SOLVE1, and stops after the assembly.

:func:`watch_solver` only lists processes (psutil): for every new process of the
STRAP program folder it records name, command line, working folder, parent and
when it was seen. Nothing is started, clicked or typed: the user solves in STRAP
while this runs. The result tells which program drives the solution and with
which arguments, so a batch variant can start it the same way.
"""

from __future__ import annotations

import os
import time
from pathlib import Path


def _proc_info(p) -> dict:
    import psutil
    info: dict = {"pid": p.pid}
    for key, call in (("name", p.name), ("exe", p.exe), ("cmdline", p.cmdline),
                      ("cwd", p.cwd), ("parent_pid", p.ppid)):
        try:
            info[key] = call()
        except (psutil.Error, OSError):
            pass
    try:
        parent = psutil.Process(info["parent_pid"]) if "parent_pid" in info else None
        info["parent_name"] = parent.name() if parent else None
    except (psutil.Error, OSError):
        info["parent_name"] = None
    return info


def watch_solver(strap_dir: Path, duration_s: float = 120.0, poll_s: float = 0.1,
                 stop_after_idle_s: float = 5.0) -> dict:
    """Record new processes started from ``strap_dir`` for ``duration_s`` seconds.

    Stops early ``stop_after_idle_s`` seconds after the last watched process ended
    (once at least one was seen). Returns ``processes`` in the order seen, with
    ``first_seen_s`` / ``last_seen_s`` and ``tree`` (parent -> children names)."""
    try:
        import psutil
    except ImportError:
        return {"ok": False, "error": "psutil is not installed (pip install psutil)"}
    home = os.path.normcase(str(Path(strap_dir).resolve()))

    def ours() -> dict[int, psutil.Process]:
        out = {}
        for p in psutil.process_iter(["exe"]):
            exe = p.info.get("exe") or ""
            if exe and os.path.normcase(os.path.dirname(exe)) == home:
                out[p.pid] = p
        return out

    before = set(ours())
    seen: dict[int, dict] = {}
    t0 = time.monotonic()
    last_alive = None
    while True:
        now = time.monotonic() - t0
        current = ours()
        alive_new = False
        for pid, p in current.items():
            if pid in before:
                continue
            alive_new = True
            if pid not in seen:
                seen[pid] = _proc_info(p) | {"first_seen_s": round(now, 2)}
            seen[pid]["last_seen_s"] = round(now, 2)
        if alive_new:
            last_alive = now
        if now >= duration_s:
            break
        if seen and last_alive is not None and now - last_alive >= stop_after_idle_s:
            break
        time.sleep(poll_s)
    procs = sorted(seen.values(), key=lambda e: e["first_seen_s"])
    names = {e["pid"]: e.get("name") for e in procs}
    tree: dict[str, list[str]] = {}
    for e in procs:
        parent = names.get(e.get("parent_pid")) or e.get("parent_name") or str(e.get("parent_pid"))
        tree.setdefault(parent, []).append(e.get("name") or str(e["pid"]))
    note = None
    if not procs:
        note = ("no new STRAP process was seen: start the solve in STRAP (models list > Solve) "
                "while this tool is running")
    return {"ok": bool(procs), "strap_dir": str(strap_dir), "seconds": round(time.monotonic() - t0, 1),
            "processes": procs, "tree": tree, "already_running_pids": sorted(before),
            **({"note": note} if note else {})}

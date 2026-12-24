# strap-mcp

Unofficial, community [MCP](https://modelcontextprotocol.io) server for **ATIR**
structural software on Windows — **STRAP**, **AutoSTRAP**, **CroSec**, the
steel section tables, and the settings of **BeamD**, **ColW** and **Found**.

It lets AI assistants (Claude, or any MCP client) turn a layered DXF plan into a
STRAP model, build and edit models, solve them and read results, compute section
properties, and manage design defaults — entirely through **files and the
STBatch command-line program**. No GUI automation, no screen reading, and no
decompiling of ATIR programs.

> **Not affiliated with, or endorsed by, ATIR Software Ltd.** STRAP, BeamD,
> AutoSTRAP and the other product names are trademarks of ATIR Software Ltd.
> This is an independent interoperability tool for your own STRAP installation.
>
> **EULA:** follow the rules of ATIR's End User Licence Agreement (EULA) before
> using this MCP.
>
> **Engineering responsibility:** models, loads and results produced with this
> tool must be checked by a qualified engineer.

## How it works

```
                     ┌─ DXF / DWG plan ── autostrap_convert ──┐
MCP client ─▶ strap-mcp ─┤                                        ├─▶ GEOM/LOADS/run/report ─▶ STBatch.exe
     ▲                   └─ settings, sections, steel tables (text files)                         │
     └──────────── parsed results, model files (read-only decoders) ◀─────────────────────────────┘
```

## Requirements

- Windows with STRAP installed (provides `STBatch.exe`) for solving/exporting.
  Everything else (DXF conversion, section properties, settings, decoding) works
  without running ATIR software.
- Python 3.10+.
- Optional: `ezdxf` (`pip install strap-mcp[dxf]`) for full DXF support; a
  built-in reader handles plain DXF files without it. DWG needs the free
  [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter).

## Install & configure

```bash
pip install -e ".[dxf]"      # from this repository
strap-mcp                    # speaks MCP over stdio
```

```json
{
  "mcpServers": {
    "strap-mcp": {
      "command": "strap-mcp",
      "env": {
        "STRAP_HOME": "C:\\STRAP",
        "STRAP_MODEL_DIR": "C:\\Users\\you\\models"
      }
    }
  }
}
```

The install folder comes from `STRAP_HOME` (or `STRAP_PATH` / `STRAPFOLDER`),
otherwise from a list of common folders (`C:\STRAP`, `C:\STRAP1`, `C:\ATIR`, …).

| Env var | Effect |
|---|---|
| `STRAP_HOME` | ATIR install folder |
| `STRAP_MODEL_DIR` | default working folder for models |
| `STRAP_MCP_READ_ONLY=1` | refuse every write and every STBatch run |
| `STRAP_MCP_DRY_RUN=1` | write files but never execute STBatch; previews INI edits |
| `STRAP_MCP_TIMEOUT_S` | max seconds per STBatch run (default 3600) |
| `STRAP_MCP_IDLE_S` | no file written this long → `stalled` (default 180) |
| `STRAP_MCP_END_PROCESSES=0` | leave the run's STRAP processes open instead of ending them |
| `STRAP_MCP_LAUNCH_FROM=install` | start STBatch in the STRAP folder (model via `DIR`) |
| `STRAP_MCP_CAPTURE=0` | do not record STRAP windows before ending a run's processes |

### How a run is judged

STBatch is a Windows GUI program: it can return while the solver keeps running
in other processes, its return code means nothing, and input errors open a
message box that waits for a click. `strap_run` therefore waits until every
STRAP process the run started has ended and the folder is quiet, then reports:

STBatch is started detached from the MCP server's stdio (stdin/stdout/stderr
are `NUL`), so it can never read from or block on the MCP protocol pipe. Runs
happen in the background, one at a time: a tool that launches STBatch waits up
to `wait_s` (default 45 s) and otherwise returns `status: "running"` with a
`job_id`; `strap_job_status(job_id)` keeps waiting. A second run while one is
active is refused with `status: "busy"`.

STBatch starts the report while the solver is still running, so a REPORT after
SOLVE in the same run file is written without results. `strap_run` therefore
builds the model with STBatch, solves it with `SOLVE1` like the GUI, waits for the whole solution, and then runs the
REPORT lines as a second STBatch call on the solved model (`phases` in the
result). `MODEL n` runs are pre-checked: `GEOMnnn.DAT` must exist, and SOLVE
without LOADS needs `FORCEnnn.DAT` (otherwise the solver stops with IO-09).


| status | meaning |
|---|---|
| `completed` | done; no error file, every REPORT output written, and with SOLVE a fresh `RESLTnnn.DAT` (a solver window still open after the results is ended) |
| `failed` | finished, but an `ERR*.LST` has text (shown cleaned in `error_text`), an output is missing, or SOLVE produced no `RESLTnnn.DAT` |
| `stalled` | no file written for `STRAP_MCP_IDLE_S` and no results; the run's own STRAP processes are ended (`ended_processes`) |
| `timeout` | still busy after `STRAP_MCP_TIMEOUT_S` |
| `refused` | not started: an input file is missing or a REPORT would open a file dialog |

Progress is judged from files only: a solver window keeps using CPU while it
waits. Only processes that did not exist before the run are ever ended. Every
result lists `processes_seen` (which STRAP programs ran, when, CPU seconds) and
`last_file_change_s`, so a stopped solution shows how far it got.

While STBatch runs, the runner reads the text of the run's windows on every
poll; a new or changed window is added to `timeline` with a screenshot (as it
happens, not at the end). A message box ends the wait after 5 s
(`stall_kind: message_box`); idle processes with no file or window change after
30 s (`waiting_for_input`); `STRAP_MCP_IDLE_S` remains the limit for busy ones.

Before it ends a stuck run, or a solver window left open after the results, the
runner records the windows of the processes that run started: title, text of
the standard controls (message boxes) and a PNG screenshot in the model folder
(`windows`; the text also goes into `error_text`). `stall_kind` says whether the
processes were idle (`waiting_for_input`) or `busy`. This is read-only: nothing
is clicked or typed, and no other application's windows are looked at.

A window whose program is frozen is reported with `responding: false` (Windows
shows it blank / "Not Responding"); its screenshot is then copied from the
screen (`screenshot_method: screen`) because a frozen program cannot draw
itself. `process_details` gives each process's command line, working folder,
threads, open files and whether its parent is still alive.

`FORCEnnn.DAT`/`MATRXnnn.DAT` without `RESLTnnn.DAT` means the stiffness matrix
was assembled but the solution did not finish — usually an unstable model.

### Before a solve (from the STRAP manual)

A batch solve stops and waits for a user who is not there in these cases, so
`strap_run` / `strap_solve_hosted` refuse up front and say why:

| Condition | Manual | What to do |
|---|---|---|
| STRAP is already open on this computer | 2.5.3.3 Multiple user support: only one copy per user | close STRAP, run again |
| `MATRXnnn.DAT` from an interrupted solution (no newer `RESLTnnn.DAT`) | 5 Solution / Setup "Backup time": STRAP offers *Resume solution* | solve once in STRAP, or `clear_solver_backup=true` (renames it to `.mcp-bak`) |
| `ZZMODEL.DIR` missing for `MODEL n` | 2.3.11: copied models are not in the model list | STRAP *File > Add a file to list* or *Utilities > Recreate models list* |

Solving from inside STRAP (documented, 2.6.3): STRAP's Utilities menu can run
`stbatch <run file>` while STRAP stays open. Add an entry with `atir_ini_set`
(section `UTILITIES`: `NumMenus`, `Name1`, `Command1=stbatch C:\models\run.dat`;
needs `confirm_command=True`, and a path without spaces).

### Model type

A `REPLACE` geometry file is read as a **space** model. Slabs and grids in the
X1–X2 plane need `model_type="GRID"` in `strap_render_geometry` (STRAP logs this
as `MODEL GRID` under `/ JOINT COORDINATES`); otherwise pinned columns leave the
model unstable and SOLVE gives no results. To copy or rebuild an existing model
use `strap_geoin_to_geometry`, which replays its whole `GEOINnnn.DAT` (units and
model type included) instead of re-typing lines.

### Verified on STRAP (built with STBatch, solved in the GUI, reactions checked)

Five test models were built through this MCP, solved in STRAP, and their
reactions read back with a report. Every load total matched:

| Test | What it covers | Sum of reactions (expected = STRAP) |
|---|---|---|
| syntax | T and L beams, `TRIANGLE`, `OFFS`, point load, partial load, joint load, element pressure, area load to beams | 14.05 / 12.0 / 9.6 t (14.05 = the offset lengthens beam 5 by 0.1 m, as the manual says) |
| grid + slab | converter: GRID, slab elements, opening, point load | 393 / 187 kN |
| grid + beams | converter: slab loads sent to beams, L beam | 393 / 187 kN |
| space | converter: 2 levels, columns, wall elements, slabs, fixed base | 756 / 370 kN |
| replay | `strap_geoin_to_geometry` rebuilding a model from its GEOIN | 393 / 187 kN |

| Line | Meaning |
|---|---|
| `COORD 2` / `MODEL GRID` | grid model, 2 coordinates per node |
| `1 COMP T H2 0.8 H3 0.6 T1 0.2 T2 0.12 MAT 1` | T beam: flange width, depth, web, flange thickness |
| `2 COMP L H2 0.5 H3 0.6 T1 0.2 T2 0.12 MAT 1` | L beam |
| `4 TH 0.2 MAT 1` | plate thickness |
| `OFFS 1 GLO BX2 0.1` + `OFFS 1 5` | rigid offset group and its beams |
| `BEAM` / `QUAD` / `TRIANGLE` headers | element types under `/ MEMBER INCIDENCES` |
| `P GLOB FX3 -2.0 XP 1.5 B 1` | point load on a beam, 1.5 m from JA |
| `DIST GLOB FX3 -1.0 -2.0 XP 1.0 2.0 B 2` | partial linear load: values, then distance from JA to the first point and the length to the next |
| `FX3 -3.0 N 5` | joint load |
| `GLOB X3` + `DIST -0.3 COORD 0 0 P 8 0 P 0 4 BEAM` | area load that STRAP distributes to the beams |

Seen in the same run:
- `/ LOAD COMBINATIONS` in an ASCII loads file creates the load case but STRAP
  applies **zero** load. Define combinations in STRAP Results instead
  (manual 12.1.6.3); `strap_render_loads` warns about this.
- STBatch's own `SOLVE` stops after the matrix assembly. The STRAP GUI starts
  `SOLVE1 MODELnnn` in the model folder instead; the MCP now does the same and the
  solution finishes (STRAP 2025: three grid slabs of 216 to 3132 nodes in 4 to 9 s,
  reactions equal to the applied loads).
- Large models can open a "Stiffness matrix" window: press Solve in it, or raise
  STRAP.INI `[SOLVER] NodesNoAsk` with `atir_ini_set`. Seen with `NodesNoAsk=1000`:
  3132 nodes asked in a GUI solve, 2337 nodes solved without a question, so the limit in
  use may be another one (a per-user setting, or the default 3000).
- STBatch leaves `autolog.exe` running and a `LOCKnnn.DAT` in the model folder;
  neither means STRAP is open, and the MCP no longer treats them that way.

## Tools (36)

**Session** — `strap_health`

**STRAP models**
- `strap_render_geometry` — batch geometry: joints, members, restraints,
  materials, sections (rectangular, tables, plates, all 8 computed `COMP`
  shapes), releases, springs, block copies, member rotation, raw sections
- `strap_render_loads`, `strap_render_run_file`, `strap_render_report`
- `strap_run`, `strap_solve_and_report` — run STBatch
- `strap_job_status` — result of a background STBatch job
- `strap_solve_hosted` — solve a built model as the STRAP GUI does (`SOLVE1 MODELnnn`
  in the model folder); `solver="SOLVSCR.EXE"` runs the older experiment
- `strap_watch_solve` — read-only: list the programs STRAP starts, with their command
  lines, while the user solves in the GUI
- `strap_solve_diagnose` — one call that tries every documented way to solve a
  built model (SOLVE1 as the GUI does; STBatch detached; STBatch in a console of its own, as the STBatch
  help says it is run; the same from the STRAP folder with `MODEL n DIR`; the
  hosted solver) and stops at the first that writes results; returns where each
  one stopped. Set `STRAP_MCP_CONSOLE=1` if the console variant works. Results
  count as solved only if they are usable: STRAP can write `RESLTnnn.DAT` after
  finding zero stiffness everywhere, so every solve also returns `solution_check`
  (zero-stiffness warnings from `ERRnnn.TMP`, not-a-number values in the results)
- `strap_read_results` — results of a model solved in STRAP, with one `REPORT`
  run: reactions (and their sums per load case), beam end forces at JA and JB,
  deflections, optionally slab moments; load combinations computed here by
  superposition (STRAP applies zero load to combinations from an ASCII loads
  file), a beam-force envelope, and the text to paste in STRAP's
  "Define/revise combinations". `ok` is false, with the reason in `error`, when
  STBatch crashed, the report has no rows, or the solution is not usable
- `strap_combine_results` — the same combinations on a saved results file, no STRAP
- `strap_design_tables` — for BEAMD / ColW / Found: reactions per column (support
  node) per case and combination, beam end forces placed along each continuous
  BEAMD beam; writes `columns_reactions.csv` and `beam_forces.csv`
- `strap_stop_job` — end the STRAP processes this MCP's job started (only on
  request, e.g. after `stalled`; never automatic, never other processes)
- `strap_list_models` — model numbers and their files
- `strap_read_geoin` — read a model's geometry command log (summary incl.
  units and model type; lines paged with `next_offset`)
- `strap_geoin_to_geometry` — replay a GEOIN log as a batch geometry file that
  rebuilds the model
- `strap_apply_to_model` — fix an existing model without STBatch: writes the
  geometry to its `GEOINnnn.DAT` (first line `REPLACE`; STRAP rebuilds the
  geometry when Geometry is opened, manual 12.1.8) and the loads to an ASCII
  `STATnnn.DAT` (manual 12.1.6.2); keeps the originals and moves stale results aside
- `strap_export` — STAAD `.std`, StruCAD `.snf`, SDNF `.sdn` export
- `strap_verify_install` — automated live checks for contributors: new model + solve + report, ADD edit, a `MODEL GRID` grid, and
  an equilibrium check (reactions read back = applied load); the bad-input case
  (message box) only with `include_error_case=true`

**AutoSTRAP (DXF → STRAP)**
- `autostrap_read_drawing` — units, extent, layers, suggested layer roles
- `autostrap_convert` — rules from the AutoSTRAP 2019 manual: beams and walls
  from parallel line pairs, columns from closed shapes, beam depths from `20/70`
  texts. Plane model = STRAP `MODEL GRID`, written as STRAP writes GRID models
  (`COMP RECT H2 <width> H3 <depth>`, pinned `X1 X2 X3` by default); space model
  over several levels (walls as shell elements, fixed base). With
  `slab_thickness` every *space* (area enclosed by beams, walls, contours) is
  meshed with shared boundary nodes; gaps < 2 cm are closed; areas enclosed by
  contour lines inside a slab are openings; spaces below the minimum size are
  skipped. Edge columns connect to the slab-edge node (offset reported).
  Loads: `dead_load`/`live_load` (kN/m on beams), `slab_dead`/`slab_live`
  (kN/m²) as element pressure or, with `slab_load_to="beams"`, as STRAP's own
  global area loads (`DIST … COORD … BEAM`) that STRAP distributes to the
  beams (what BEAMD needs); `point_loads_json` (point beam loads or joint
  loads). `flanged_beams=true`: a 3rd/4th parallel line makes an L/T section
  (`COMP L|T H2 <flange width> H3 <depth> T1 <web> T2 <flange thickness>`).
  One-way slabs: `slab_load_to="beams_x"`/`"beams_y"` (strips, 50% to each end
  beam). `self_weight=true` adds `SELF X3 -1` to DEAD. `force_unit="TON"` writes
  the model in M/Ton as STRAP itself does (`/ Units M Ton`).
  Wall openings: the two lines across a wall plus `80/240` (height) and `+105`
  (sill, default 100) on the wall layer; walls drawn broken at the opening or
  continuous both work. Curved beams become a chain of straight beams.
  `column_offsets=true` (space) writes `OFFS` so off-centre columns keep their
  axis. `beam_piece_length` splits beams so results exist along spans.
  One drawing per floor (space): `floor_drawings_json='[{"z": 6, "path": "f2.dxf"}]'`;
  each level's beams and slabs come from its drawing, the columns and walls
  under a level from that level's drawing (beams and slab mesh of the floor
  below get nodes where they stand); levels not listed use `path`.
  The report's `beamd` part (also `beamd_lines.json`)
  lists continuous beams (spans meeting at < 30°), spans, sections, end
  supports by the manual's BEAMD transfer rules, their STRAP member numbers per
  level and each column's support node
- `autostrap_inspect_dxf`, `autostrap_check_dxf`, `autostrap_status`

**CroSec & steel tables**
- `cros_list_shapes`, `cros_section_properties` — CroSec's 30 parametric shapes
  evaluated headlessly: area, centroid, Ix/Iy/Ixy, principal axes, moduli, and a
  ready STRAP property line
- `steel_table_items`, `steel_table_write`, `steel_table_read` — the documented
  steel-table ASCII exchange format
- `coldformed_list_shapes`, `coldformed_add_shape` — user cold-formed shapes in
  `USERSECT.DAT`

**Settings of STRAP / BeamD / ColW / Found / bar schedules / CroSec**
- `atir_ini_read`, `atir_ini_set` — lossless edits of the program INI files
  (design codes, concrete, covers, bar tables, units…); protection entries are
  never shown or written; menu commands need explicit confirmation

**Status** — `beamd_status`

## Typical workflow: drawing → solved model

1. `autostrap_read_drawing("plan.dxf")` → check units/extent, confirm the
   suggested layer roles with the user.
2. `autostrap_convert(path, roles_json, slab_thickness=0.2, slab_dead=2,
   slab_live=3)` (plane GRID) or `model="space", levels_json="[3, 6]"` → `geom_in.dat`, `loads_in.dat` and a report of
   what was detected (and what was not).
3. Build: `strap_run` with `MODEL NEW <title>` / `GEOM geom_in.dat` /
   `LOADS loads_in.dat` / `END`.
4. Solve: `strap_solve_hosted` (or `SOLVE` in the run file of step 3). If it does not
   finish, `strap_solve_diagnose` shows where each way of solving stops.
5. Results: `strap_read_results` (with your combinations), then
   `strap_design_tables` for BEAMD / ColW / Found.

## Limits (honest)

- Solving and exporting go through STBatch; ColW, Found and BeamD **design
  runs** have no documented headless trigger. Their settings are editable here;
  their project files (`.CLM`, BeamD, Found) are not decoded yet.
- Solving uses `SOLVE1 MODELnnn`, the command the STRAP GUI runs. ATIR does not
  document it; it was read from the process list and tested on one STRAP 2025 install.
- `autostrap_convert` meshes slabs only where beams, walls and contours are
  parallel/perpendicular to the mesh direction (`slab_mesh_angle`); with one
  drawing per floor, a column or wall standing on nothing below (no beam,
  slab, column or wall) is only reported, not fixed; I, T and L shaped columns get direct properties (A, I2, I3), not STRAP's
  computed sections; it depends on drawings that keep element types on separate
  layers. BEAMD's own files are binary: the `beamd` lines are data to
  enter/check in BEAMD.
- Lines not yet run on STRAP: `SELF X3 -1`, `#SET UNITS` in reports, beam-force
  and element-result report loops, `OFFS` with several components, the console
  launch.
- Binary model/result files are not decoded (readers are held back pending a
  licence-terms review).
- STRAP design parameters (`POSTPnnn.DAT`) are not decoded.
- The live STBatch behaviour behind `strap_run`/`strap_export` still needs a run
  of `strap_verify_install` on a machine with STRAP.

## Development

```bash
pip install -e ".[dxf,dev]"
pytest                                   # no ATIR software needed
STRAP_DEMO_DIR="C:\STRAP\demo" pytest    # + checks against ATIR's demo models
STRAP_MCP_DXF_DIR="C:\drawings" pytest   # + your own drawings
```

ATIR files (help, demo models, saved projects) are never committed. See
`CONTRIBUTING.md` and `research/DEEP_RESEARCH.md` (findings and roadmap).

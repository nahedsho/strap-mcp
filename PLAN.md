# strap-mcp — plan (original, phase 0)

> **Status (2026-12-09):** phases A–H of the roadmap in
> [`research/DEEP_RESEARCH.md`](research/DEEP_RESEARCH.md) are implemented; that
> file is the current master plan. This document is kept for its phase-0 findings.
> The publication gate in §6 below still applies.

Unofficial, community MCP server for **ATIR STRAP 15** (structural analysis) and
**BeamD 15** (RC beam design/detailing) on Windows. Everything is **headless and
file-based**: no GUI automation, no keystroke/screen reading, no decompiling of
ATIR executables.

> Not affiliated with, or endorsed by, ATIR Software Ltd.

---

## 1. What is established (verified against the shipped help)

Sources extracted from the trial installer `ATIRINSTALL_15.4.0.8_student`:

| File | Content | Status |
|---|---|---|
| `strap/stbatch.chm` | STBatch run-file + report language | ✅ read in full |
| `strap/strcm.chm` | Command Mode manual, 119 topics | ✅ read; grammar → `COMMAND_REFERENCE.md` |
| `strap/appendix.chm` | **Batch mode** + Command mode + Model Wizard + BCF.DAT (405 topics) | ✅ read; routes → `DOCUMENTED_ROUTES.md` |
| `strap/strap.chm` | main manual (18 MB) | extracted (utilities/exports read) |
| `beamd/beamd.chm` | BeamD manual | ✅ read (routes → `DOCUMENTED_ROUTES.md`) |
| `autostrap.chm`, `colw.chm`, `found.chm`, `stable.chm` | AutoSTRAP + design modules + steel tables | ✅ read (routes catalogued) |
| `strap/beamd.par`, `strap/bmproj.par` | BeamD parameter blocks | **binary** (not text) |

### STBatch run-file grammar (confirmed)

```
MODEL  CURRENT | NEW (DIR folder) title | nnn (DIR folder)
GEOM   geoin_filename       # optional; omitted/empty -> GEOINnnn.DAT; first line REPLACE|ADD
LOADS  loads_filename       # optional; omitted/empty -> recalculate applied loads
SOLVE                       # optional; required for NEW models when results requested
REPORT report_file output_file   # fixed output_file avoids the *.ext/* dialog prompt
END                         # required, last
```

### Report language (confirmed)

- Sections `[SECTIONS]` / `[REPORT]` / `[END]`.
- `#IF <cond>` … `#ELSE` … `#ENDIF` (nestable). Conditions: `NODE BEAM ELEMENT
  SOLID REST MATERIAL PROPERTY COMPOSITE OFFSET LOAD COMB SPRING SYST RESULTS`.
- `#LOOP <type>` … `#ENDLOOP`. Entity loops: `NODES BEAMS ELEMENTS SOLIDS
  RESTRAINT MATERIAL PROPERTY OFFSETS SYSTEM SPRING LOAD COMB DEFLECT REACTIONS
  SPDEFLEC AXIAL SPSTRESS`.
- Result loops: `BRESULT NEEDS (FORCES|DEFLECT|AXIAL)`, `ERESULT NEEDS
  (MOMENT|FORCE|STRESS|S-|PRINCP-|WOOD|Q|AREA|NODES)`, `SOLRESUL NEEDS
  (STRESSES|PRINCIPAL|NODES)`; `#LOOP BYLOAD` is the only allowed nested loop.
- `#SET COMMAND char`, `#SET UNITS LENGTH|WEIGHT …`, `#SET FORMAT n.d …`,
  `#SET ZERO YES|NO`, `#SET NAME UNITS …`.
- `#DEFINE R|I|S n equation|INI`, `#VAR_Rn`, `#VAR_In`; variables from
  STRAP.INI `[STBATCH] VARn=value`.
- Full parameter catalog embedded in `report.py` (nodes, beams, elements,
  solids, offsets, materials, properties, combinations, loads, deflections,
  beam/element/solid/spring results, global `#_…` variables).

### Confirmed data-file facts

- Model list index is `ZZMODEL.DIR` — undocumented, binary, "cannot be edited by
  the user" (so we enumerate models by scanning `GEOMnnn.DAT` etc., not by
  parsing the index).
- A geometry ASCII file must start with `REPLACE` or `ADD`; a load file must
  start with `ASCII`.
- **The batch geometry/load grammar is now confirmed** and documented in
  `research/COMMAND_REFERENCE.md`. Two header dialects exist — **Batch mode**
  (canonical, what STBatch reads: `/ PROPERTY NUMBER`, `/ BEAM END RELEASES`,
  `/ MATERIAL`, `/ PROPERTY DEFINITION`, `/ DUPLICATE A BLOCK`, `/ UNITS`,
  `/ LOAD COMBINATIONS`) vs **Command mode** (`/ PROPERTIES GROUPS`,
  `/ MATERIALS TABLE`, `/ PROPERTIES TABLE`, `/ MEMBER RELEASES`,
  `/ COMBINATION`). Same command bodies; generation `TO/BY/EQ/DIS/MUL/PROJ`,
  meshing `QUAD/TRI/BEAM` + `GRID`.
- **The region-suffixed data tables are ZIP archives** (renamed extensions) with
  plain-text members: steel sections (`stdstr.*`), load factors (`loadfct.*`),
  load patterns (`pattern.*`), vehicle loads (`vehicles.*`), steel stress limits
  (`bcf.*`), damping (`udamps.*`). Readable with `zipfile` — no binary decoding.
- `beamd.par` / `bmproj.par` are binary parameter blocks, not editable text.

---

## 2. Architecture

```
strap_mcp/
├── config.py     discovery of STRAP/STBatch/BeamD + safety flags
├── geometry.py   GEOINnnn.DAT batch-geometry writer (typed helpers + raw)
├── loads.py      batch-load file writer
├── report.py     report-template writer + full parameter catalog
├── stbatch.py    run-file writer + subprocess executor
├── results.py    delimited report parser
└── server.py     MCPServer (mcp 2.x) + tool surface
```

All state lives on disk (batch files, run files, reports, model data). The server
is stateless between calls; the model folder is the source of truth.

### MCP tools (v0)

| Tool | Purpose |
|---|---|
| `strap_health` | discovery + safety status |
| `strap_list_models` | enumerate models via data-file scan |
| `strap_render_geometry` | build a GEOM file from JSON (joints/members/…) |
| `strap_render_loads` | build a LOADS file from JSON load cases |
| `strap_render_run_file` | build a STBatch run file |
| `strap_render_report` | build a report template |
| `strap_run` | execute STBatch, read back ERR*.LST + outputs |
| `strap_solve_and_report` | full pipeline (geometry→loads→solve→report→parse) |
| `beamd_status` | honest BeamD headless status |

---

## 3. Capability map

### STRAP — input (build models)

| Feature | Route | Status |
|---|---|---|
| Nodes / joints (+ `TO/BY/EQ/DIS/MUL` generation) | `/ JOINT COORDINATES` | ✅ grammar confirmed |
| Members / beams (+ `JC`/`ANGLE`, `GRID`) | `/ MEMBER INCIDENCES` | ✅ grammar confirmed |
| Restraints (+ rigid links) | `/ RESTRAINTS` | ✅ grammar confirmed |
| Materials (named + `VALUE`) | `/ MATERIAL` | ✅ grammar confirmed |
| Properties / sections (`COMP`/`TAB`/`THICK`/`A`) | `/ PROPERTY DEFINITION` | ✅ grammar confirmed |
| Beam end releases | `/ BEAM END RELEASES` | ✅ grammar confirmed |
| Springs | `/ SPRINGS` | ✅ grammar confirmed |
| Meshes (QUAD/TRI/BEAM + GRID) | `/ MEMBER INCIDENCES` | ✅ grammar; builder wrapper pending |
| Duplicate / copy / translate / rotate | `/ DUPLICATE A BLOCK` | ✅ grammar; builder wrapper pending |
| Solids | `/ SOLIDS` (Command Mode) | ⚠️ not in the batch header list — unverified for batch use |
| **Parametric generation** | **Model Wizard template** (`INIT`/`MENU`/`DIMENSIONS`/`CHECK`/`PROP`/`LOADS MENU`/`COMMANDS`/`LOAD COMMANDS`) → resolves to GEOIN/STAT | ✅ format documented; instantiator to build |
| User steel sections | steel-table ASCII + `USERSECT.DAT` | ✅ format documented |

### STRAP — loads

| Feature | Route | Status |
|---|---|---|
| Beam / joint loads, displacements, pressure, global loads, combinations | batch load file | ✅ route |
| Load combinations | `/ LOAD COMBINATIONS` | ✅ route |

### STRAP — solve + results (read back)

| Feature | Route | Status |
|---|---|---|
| Solve | STBatch `SOLVE` | ✅ |
| Nodes/beams/elements/solids/materials/properties/springs/offsets/combinations/load titles | STBatch report loops | ✅ |
| Deflections, beam forces, span deflections, axial stresses, reactions | report loops | ✅ |
| Element results (moments, forces, stresses, principal, Wood-Armer, rebar areas) | `ERESULT NEEDS …` | ✅ |
| Solid results, spring stresses | `SOLRESUL` / `SPSTRESS` | ✅ |
| Per-load vs envelope | `#LOOP BYLOAD` | ✅ |

### STRAP — data tables & config (readable / editable headless)

| Feature | Route | Status |
|---|---|---|
| Steel sections | `stdstr.*` (ZIP→text) + steel-table ASCII + `USERSECT.DAT` | ✅ readable / editable |
| Load factors | `loadfct.*` (ZIP→text) | ✅ readable |
| Load patterns / vehicle / damping | `pattern.*`, `vehicles.*`, `udamps.*` (ZIP→text) | ✅ readable |
| Steel buckling factors | `BCF.DAT` (fixed-column ASCII) | ✅ readable / editable |
| STRAP.INI `[UTILITIES]` / `[STBATCH]` / `[MISC] Delimiter=` | config | ✅ documented |

### STRAP — not possible headless (documented gaps)

| Feature | Why |
|---|---|
| Steel design, concrete design (beams/columns/walls/slabs) | no file/CLI route documented (results are display/print/DXF/`.CLM` binary only) |
| Reading existing model's applied loads | `STATnnn.DAT` is binary post-import; only load *titles* export |
| STAAD / StruCAD-SDNF / SIX export without GUI | documented as GUI menu options; not shown to be scriptable |

### BeamD — status

| Aspect | Route | Status |
|---|---|---|
| Input | none documented | ❌ no CLI/API/ASCII |
| Beams in | `Bnnn.BMD` + `BMPROJ.ATR` (binary) | ⚠️ gated (Track E) |
| Design/detailing run | interactive only | ❌ |
| Outputs | DXF drawings, bar schedules, RTF/PRN, `.SRV` | ⚠️ read-only, unverified |

---

## 4. Safety model (defaults for every tool)

1. **`read_only`** — refuse `MODEL NEW` / `SOLVE` / any write.
2. **`dry_run`** — generate files, never execute STBatch.
3. **No prompts** — run files always use fixed output names (never `*.ext`).
4. **Read-back verification** — after every run, read `ERR*.LST` and produced
   outputs and surface them; never report success without checking.
5. **Explicit target dir** — a run always names its model folder; no silent
   writes into a user's active model.
6. **Delimited, machine-friendly output** — default report templates emit
   comma-separated rows so results parse cleanly into structured data.

---

## 5. Roadmap

- **Phase 0 (done)** — extract all help files, confirm run/report grammar, the
  full batch-mode + Command Mode grammar, Model Wizard format, and every
  documented ASCII/file route; scaffold the package + tools; capability map.
- **Phase 1 — build the headless readers/writers (no STRAP needed).** Add
  `strap_read_table` (unzip+parse `stdstr`/`loadfct`/`pattern`/`vehicles`/`bcf`),
  a **Model Wizard template instantiator** (`wizard.py`: resolve `#var`/`@var`/
  expressions → GEOM/LOADS), and complete the geometry/loads builders (meshes,
  rigid links, solids, duplicate).
- **Phase 1b — AutoSTRAP DXF prep (done).** `autostrap.py` + tools
  `autostrap_inspect_dxf`, `autostrap_check_dxf`, `autostrap_status`. AutoSTRAP's
  DXF→model conversion is **interactive** (no documented headless converter), so
  the MCP's role is file-based: parse an ASCII DXF, summarise layers/entities,
  and audit it against the documented import rules (one element type per layer;
  beams/walls = parallel lines; columns = closed shapes; heights from `20/70`
  text) before the one interactive step. The model AutoSTRAP creates is then
  driven by the `strap_*` tools. No GUI automation.

### Product namespaces (one server)

| Namespace | Scope | Headless reality |
|---|---|---|
| `strap_*` | STBatch build→solve→report | ✅ full (done) |
| `autostrap_*` | DXF inspect/audit + handoff | ✅ file-based prep (done); conversion itself is interactive |
| `cros_*` | `crosec.atr` section catalog (**plain text**) | ⏳ read/author (planned) |
| `stable_*` | steel tables + `usersect.dat` (**plain text**) | ⏳ read/author (planned) |
| `beamd_*` / `found_*` | parse `.PRN`/`.RTF`/`.SRV`/DXF **outputs** | ⏳ read-only (planned); no headless input exists |
| ColW | binary `colsct.atr` / `.CLM` only | ❌ not file-addressable; GUI out of scope |

> Verified file-type split (`od`/byte scan of the install): **text & authorable**
> — `crosec.atr`, `usersect.dat`, `coef.dat`, `vehicles.dat`, `BCOO.ATR`;
> **binary, no documented writer** — `colsct.atr`, `steeln.dat`, `Beamd.par`,
> `BMPROJ.par`, per-model `.CLM`/`.BMD`. GUI automation is needed *only* to feed
> interactive design input into ColW/BeamD/Found; it is deliberately excluded.

- **Phase 2 — live verification (needs trial).** Install STRAP, run the Track B
  matrix: `MODEL NEW → GEOM → LOADS → SOLVE → REPORT → parse`, exit codes,
  `ERR1.LST` vs `ERRnnn.LST`, model numbering, units, and header-spelling
  tolerance. This is the last correctness gate.
- **Phase 3 — end-to-end loop + round-trip.** Verify a hand-checked model
  build→solve→read-back→compare.
- **Phase 4 — BeamD (gated).** Only after legal review of the black-box format
  study; no reverse engineering of binaries.
- **Phase 5 — packaging & community.** PyPI + `uvx`, MCP client config, the
  "unofficial / not affiliated" notice, engineering-responsibility disclaimer,
  contribution guide.

---

## 6. Open questions / next research

1. ~~Exact GEOM/LOADS field layouts~~ **RESOLVED** — command grammar confirmed
   from `strcm.chm` (see `COMMAND_REFERENCE.md`); remaining risk is only
   live-verification against a running install (Track B).
2. **STBatch exit codes + error file naming** (`ERR1.LST` vs `ERRnnn.LST`) — Track B3.
3. **Model numbering** for `MODEL NEW` — does STBatch assign the next free number? (B1.)
4. **Units round-trip** — `#SET UNITS` vs the model's own units (B4).
5. **Whether STAAD/IFC/DXF export is scriptable** — Track A.
6. **BeamD `.SRV` / bar-schedule text content** — Track C.
7. **Legal** — Track F (EULA 5.1.2 scope, interoperability exceptions, trademarks)
   before any Track E code is published.

> EULA note: this project builds only on documented file/CLI surfaces. The
> binary-format study (Track E) is **gated** and will not be published without a
> legal review; nothing here decompiles, disassembles, debugs, hooks or patches
> ATIR executables or DLLs.
>
> **Status:** the black-box readers for undocumented ATIR data files are **not
> part of this public repository**; they are held back until the EULA §5.1.2 /
> interoperability review is done.

# Deep research — full ATIR control through files (no GUI)

Date: 2026-12-09. Scope: STRAP, AutoSTRAP, BeamD, ColW, CroSec, Found (+ steel tables,
bar schedules). Method: the shipped help (1,598 topics converted to text under
`research/text/`, via `research/tools/chm2txt.py`), the plain-text config/data files,
and ATIR's **own demo models** in `<install>\demo` (14 models written by licensed ATIR
software). **No ATIR executable was run, decompiled or disassembled.** Binary formats are
studied black-box only (correlating known values in text files against data files).

---

## 1. The control model

There are two kinds of control, and they have different ceilings:

| | What it means | Ceiling |
|---|---|---|
| **Data control** | read + write every model/project/parameter file | ~all data, given format decoding |
| **Execution control** | make a program *compute* (solve, design) without a human | **STBatch only** (STRAP solve + report) |

STRAP is the **hub**: the design modules pull their input from a solved STRAP model
(Found reads support reactions + column sizes; BeamD receives beams from the concrete
module; CroSec sections go into STRAP property tables). So the strongest lever is: build
and solve the STRAP model headlessly, and author every module's parameters/defaults as
files. The one hard limit: ColW / Found / BeamD **design runs** have no documented
headless trigger, so a final "compute" may still need the module opened once. Everything
around that step (inputs, parameters, defaults, outputs) is file-controllable.

---

## 2. File inventory (verified by byte scan)

### Plain text — read + write now
| File | Product | Content |
|---|---|---|
| `GEOINnnn.DAT` | STRAP | geometry command log; **replayed into GEOMnnn.DAT** (source of truth — `recover_model_geometry`) |
| `POSTPnnn.DAT` | STRAP design | design-postprocessor parameters, Fortran fixed-format (flags, cover, fy/fc, …) |
| `strap.ini` (41 KB) | STRAP | settings, `[UTILITIES]`, `[STBATCH]` vars, `[MISC] Delimiter` |
| `beamd.ini` (19 KB) | BeamD | design code, units, drawing settings |
| `colw.ini` (6.6 KB) | ColW | `[PARAMETERS]` code, concrete, cover, bar dia min/max, spacing, L/k, braced |
| `found.ini` (1.7 KB) | Found | units, code, `[BARS]` table, min spacing, rounding |
| `barsw.ini` (20 KB) | bar schedule | schedule settings |
| `cross.ini` | CroSec | last `.SEC` file + folder |
| `crosec.atr` | CroSec | section-type catalog (`name@bitmap.bmp`) |
| `usersect.dat` | steel tables | cold-formed section definitions |
| `coef.dat`, `vehicles.dat`, `BCOO.ATR` | STRAP | coefficient / vehicle / misc tables |
| `dxf.ini` | STRAP/AutoSTRAP | DXF output header template |

### Binary — read/write needs black-box decoding
| File | Product | First findings |
|---|---|---|
| `GEOMnnn.DAT` | STRAP geometry | binary; layout notes held back pending EULA review (see PLAN.md §6) |
| `STATnnn.DAT` | STRAP loads | binary (help: "not readable"; STBatch exports titles only) |
| `RESLTnnn.DAT`, `FORCEnnn.DAT`, `ELRESnnn.DAT`, `RESDBnnn.DAT` | STRAP results | binary |
| `COMBnnn.DAT` | STRAP combinations | binary |
| `CONCnnn.DAT`, `BMLDnnn.DAT`, `NDLDnnn.DAT`, `BRIDGnnn.DAT`, `VIEWnnn.DAT` | concrete design / beam loads / node loads / bridge / view | binary |
| `ZZMODEL.DIR` | model list | binary; layout notes held back pending EULA review (see PLAN.md §6) |
| `nnn.SEC` | CroSec | binary (`demo\cfs.sec` sample, 31 KB) |
| `nnn.CLM` | ColW | binary, no sample |
| `Bnnn.DAT/.BMD`, `BMPROJ.ATR`, `beamd.par`, `bmproj.par` | BeamD | binary, no sample |
| footing project file | Found | binary, no sample |

### Exchange formats
| Route | Direction | Notes |
|---|---|---|
| STBatch run/report | in+out | **only headless executor** (documented) |
| `.SLE` reaction file | STRAP → STRAP | reactions of one model applied as global loads to another |
| DXF | in (STRAP convert, AutoSTRAP, CroSec section import) / out (all modules) | conversion steps are interactive |
| STAAD input | in | utility writes GEOM/STAT/COMB (interactive utility) |
| `.PRN` / `.RTF` / `.SRV` | BeamD out | print text, Word, Revit reinforcement |

---

## 3. Grammar gaps found in our builder (from the 14 real GEOIN logs)

Header usage across ATIR's own logs vs what `geometry.py` emits:

| Header (count) | Builder today | Real syntax example |
|---|---|---|
| `/ MEMBER INCIDENCES` (502) | ✅ | |
| `/ JOINT COORDINATES` (150) | ✅ basic | **generation**: `26 3.275 2.135 3. TO 28 19.075 2.135 3. EQ` |
| `/ PROPERTIES TABLE` (120) | ⚠ partial | `UNITS CM` + `1 COMP RECT H3 20. H2 50. MAT 1 SF2 0. SF3 0.`, `COMP L … T1 20. ORIENT 1` |
| `/ WALLS` (99) | ❌ | wall definitions |
| `/ PROPERTY NUMBER(S)` (50) | ✅ | |
| `/ RESTRAINTS` (44) | ✅ | `X1 X2 X3 X4 X5 1 TO 3` |
| `/ MATERIAL` (22) | ✅ | |
| `/ MEMBER RELEASES` (16) | ❌ (we emit `/ BEAM END RELEASES`) | `MA MB 24 23 7 5 10` |
| `/ COPY` (3) | ❌ | block copy |
| `/ SPRINGS`, `/ SOLIDS` | ✅ | |
| `BETA <angle> <beams>` | ❌ | member rotation |

The demo GEOIN files are a **free regression corpus**: every line in them is a line STRAP
itself wrote, so the builder should be able to *produce* and the parser *read* each one.

---

## 4. Per-product control plan

### STRAP — target: full
- **Write**: complete GEOIN grammar (§3), loads/combinations, `POSTP` design parameters,
  `strap.ini`. Execute via STBatch.
- **Read**: STBatch reports (documented) **plus** direct binary readers for GEOM / RESLT /
  FORCE / ELRES (black-box, demo corpus) so results can be read without a report template;
  model list.
- **Idea — headless AutoSTRAP**: since we parse DXF ourselves (`autostrap.py`), we can
  convert a layered DXF *directly* to GEOIN (beams = parallel line pairs, columns = closed
  shapes, heights from `20/70` text) and solve via STBatch — AutoSTRAP's documented rules,
  reimplemented, no GUI.

### AutoSTRAP — target: replace the interactive step
- DXF inspect/audit (done) → **DXF → GEOIN converter** (above) → STBatch.
- Optional: author DXFs with correct layers (or pair with an AutoCAD MCP).

### BeamD — target: data control; design run needs one open
- **Write**: `beamd.ini` defaults now; beam files (`Bnnn.*`, `BMPROJ.ATR`, `.par`) after
  black-box decoding from licensed-install samples.
- **Read**: `.PRN` text, `.RTF`, `.SRV`, DXF outputs.
- **Feed**: beams come from STRAP's concrete module (`BMLDnnn.DAT` = beam loads in demo).

### ColW — target: data control
- **Write**: `colw.ini` `[PARAMETERS]` now (code, concrete, cover, bars, spacing, L, k,
  braced); `.CLM` after decoding from samples.
- **Read**: printed/DXF output; `.CLM` after decoding.

### Found — target: data control
- **Write**: `found.ini` now (units, code, bar table, spacing); project file after decoding.
- **Feed**: reads reactions + column sizes from the solved STRAP model automatically —
  so controlling STRAP controls Found's loads.

### CroSec — target: full data control
- **Write**: `crosec.atr` catalog, `cross.ini`; `.SEC` after decoding (`demo\cfs.sec` is a
  real sample to start from). Sections reach STRAP as property-table entries — our
  `/ PROPERTIES TABLE` support covers the hand-off.

---

## 5. Black-box decoding method (safe for open source)

1. Take a pair of files where one side is known (GEOIN text ↔ GEOM binary in the demo set;
   later: a licensed-install sample before/after a single change).
2. Search for the known values (float32 LE, int16/int32, padded ASCII).
3. Infer record layout (header, stride, field order); write a reader + a round-trip test on
   every demo file.
4. Only write a binary format once a **read → write → byte-identical** round-trip passes on
   all samples.
5. Never decompile/disassemble/debug an ATIR executable; check the EULA reverse-engineering
   clause before publishing binary writers (readers first).

Samples still needed from a licensed install (Track B extension): one `.CLM`, one Found
project, one BeamD project (`Bnnn.*` + `BMPROJ.ATR`), each saved twice with exactly one
parameter changed.

---

## 6. Phased roadmap

| Phase | Deliverable | Needs licensed install? |
|---|---|---|
| **A** | GEOIN grammar complete (§3) + demo-corpus regression tests | no |
| **B** | INI tools: read/write `colw.ini`, `found.ini`, `beamd.ini`, `strap.ini`, `barsw.ini`, `cross.ini` (typed sections) | no |
| **C** | Text data tools: `crosec.atr`, `usersect.dat`, `POSTP` parameters (map fields to help) | no |
| **D** | **DXF → GEOIN converter** (headless AutoSTRAP) | no (verify with STBatch later) |
| **E** | Binary readers: GEOM, RESLT, FORCE, ELRES, COMB (demo corpus) | no |
| **F** | Live verification: STBatch Track B matrix | **yes** — declared via `STRAP_MCP_LICENCE` / `atir_confirm_licence` |
| **G** | Design-module binary formats (`.CLM`, `.SEC`, BeamD, Found) | **yes** (samples) — same declaration |
| **H** | Packaging for open source: PyPI, docs, "not affiliated" notice, EULA check | — |

Honest coverage estimate once A–G are done: **~all data** for every product; **execution**
headless for STRAP solve/report; design computation in ColW/Found/BeamD may still need the
module opened once on prepared files.

---

## 7. Licence policy (binding for all phases)

The MCP **asks, never checks**. No registry access, no licence files, no calls into
ATIR's licence DLL — enforced by `licence.py` (deny-list + `guard_path`) and by
`tests/test_licence.py::test_source_never_touches_registry`. Phases F/G tools that
launch ATIR executables require a user declaration (`licensed` | `trial`).

## 8. Phase A results (2026-12-09)

- Builder: `COMP` sections for all 8 shapes (validated against manual order and
  required dims), `UNITS` in property tables, `COPY` blocks, `BETA` rotation.
- `geoin.py`: GEOIN/GEOM reader with canonical header map; **round-trips all 14
  demo logs**.
- Model-list reader: held back pending EULA review (see PLAN.md §6).

## 9. Phase B results (2026-12-09)

- `atirini.py`: lossless INI reader/editor. All 8 shipped INI files round-trip
  **byte-for-byte** (beamd.ini needed a strict line-ending split: a non-English
  title contains byte 0x85, which `str.splitlines()` treats as a newline).
- Surface: ~4,000 keys (strap 1,866 · barsw 891 · beamd 849 · colw 337 · found 92).
  Code-specific tables in `*-UK/-EU/-US/-CA/-IS/-BR/-XX` sections; BeamD detailing
  rules, bar-shape library (`barsw [BARn]`), post-tensioning data, Eurocode annexes.
- Precedence (documented, `strap/strapini.txt`): per-user Setup values override
  the INI; the INI is the installation default. Tools state this; the MCP never
  reads per-user settings. INI-only options (`[MISC] SectionUnit`, `GeoLineType`,
  `DispLineType`, `DiagramLineType`, `Delimiter`, `DelimiterTitle`) are authoritative.
- `Delimiter` is an ASCII code (44 = ','); report parsing now uses it.
- Conventions: `xx` prefix disables a key/section; `[BS8007]` is duplicated in
  strap.ini (first occurrence wins). (Earlier note of a duplicate `[STBATCH]` was a
  shell-output artifact — wrong.)
- Safety: protection/licence names never read or written; `[UTILITIES] CommandN`
  (commands STRAP runs) needs `confirm_command=True`; one-time `.mcp-orig` backup;
  read_only / dry_run honoured.
- Found for later: ATIR ships STBatch export jobs `STAAD.DAT`, `STRUCAD.DAT`,
  `XSTEEL.DAT` (+ `.rpt`) → headless STAAD / StruCAD / SDNF export (Phase F).

## 10. Phase C results (2026-12-09)

### CroSec catalog (`crosec.atr`) — `cros.py`
- A parametric shape language: `/param` (internal = label), `/Vars`, `/Check`
  (condition → message, error when TRUE), `/Definition` (relative moves),
  `/Dimlines` (display dimension lines, 1 shape), `/end`. Trig in **degrees**.
- `@JUMP` **returns the pen to the start of the contour just closed**; the next
  move is pen-up. Evidence: under that rule all three voided decks lay out their
  voids symmetrically and the centroid falls exactly at mid-width (600.000 of
  1200); "relative to the last vertex" put voids above the deck. First contour =
  solid, rest = holes.
- Verified exactly: RHS (A, Ix), triangle, pentagon, hexagon, octagon, dodecagon,
  Pier 1 (stadium with 3 voids). "Circle (app.)" is a 16-gon.
- Expressions use a whitelisted AST walker (no `eval`).
- Added geometry checks CroSec's catalog lacks (e.g. Pier 1 with B < B1 + H gives
  negative straight length and voids outside the outline).
- J not computed. STRAP property line maps drawing y → local x2 (I3 = Ix,
  I2 = Iy): **assumption, verify in Phase F**.

### Steel-table ASCII (`stable.chm`) — `steeltab.py`
- Fully documented: `#` + 8-char type name + shape code in **column 14**; 6 rows per
  section, 16-char title, 36 items in 10-column fields with mandatory decimal
  point; `END`. Item tables (hot-rolled, type 30 cold-formed) were images in the
  help and are transcribed in `HOT_ROLLED_ITEMS` / `COLD_FORMED_ITEMS`.
- STRAP imports it via the steel-table utility (one interactive step).

### USERSECT.DAT — `steeltab.py`
- Matches the documented layout plus: each block repeats its title; line 1 has
  two undocumented int fields (cols 26-33, preserved); factor lines are padded to
  8 five-column fields; a whitespace line follows the final END.
- Lossless round trip; the writer **regenerates all 24 shipped shapes exactly**.

### POSTPnnn.DAT — deferred to Phase G
- Structure visible (5-int header, Fortran fixed-format blocks, T/F flags) but no
  documentation; field meanings need before/after samples from a licensed install.
  Not guessed.

## 11. Phase D results — DXF/DWG → STRAP (2026-12-09)

- `dxfgeom.py`: two backends giving identical primitives — ezdxf (blocks, arcs,
  bulges, splines) and a built-in tag reader. Real-world finding: the user's
  `floor-plan-apartment.dxf` (minimal R12, LWPOLYLINE without subclass markers) is
  rejected even by ezdxf's recover mode; the built-in reader handles it. DWG via the
  ODA File Converter when installed (not installed here → clear error).
- Unit plausibility: the same file declares mm but is drawn in metres (12 × 9 m,
  "108 m2" label, dimension texts "12000"); the converter warns and suggests units.
  `photocad-broadway-baker-plans.dxf` is an A4 sheet in mm (216 × 300) → `drawing_scale`.
- `dxf2strap.py`: AutoSTRAP's documented rules (roles per layer, parallel line pairs
  within min/max width, closed shapes → columns, `20/70` texts → depth, plane / space
  models, base supports). Member axes written explicitly (beams `ANGLE 90` from the
  documented BETA definition; columns BETA = plan angle) instead of relying on
  STRAP's default axes (an image in the help).
- Apartment: 7 walls (two collinear interior walls merge), 0.20/0.25 m, 10 nodes,
  3-D: 204 shell elements, 189.000 m², all base nodes supported — matches hand count.
- Synthetic frame: beams extended to column centres, split at columns, `30/60` text,
  rotated (30°) and L-shaped columns, 2-storey counts — all as expected.
- Binned line pairing gives results identical to brute force (4.4× faster on 6,109
  segments). Mixed-content layers trigger a warning.
- Not generated: slab meshes, wall openings, L/T flanges, eccentric offsets.

## 12. Phase E — binary model files

Decoder and findings held back pending EULA review (see PLAN.md §6).

## 13. Phase F/G/H

- F: `strap_export` (ATIR templates, fixed output name — shipped jobs use the
  dialog-opening `*.ext` form), `strap_verify_install` (B1/B3/B6, model number from
  the new GEOMnnn.DAT file). Tested with a fake STBatch only; **no ATIR executable was run**.
- G: save-comparison tooling for contributors — held back pending EULA review (see PLAN.md §6).
- H: README, CONTRIBUTING, LICENSE (MIT), ruff rules, wheel (31 files, no ATIR
  content), fresh-venv install, MCP stdio end-to-end test, read-only
  audit test (found and fixed: render tools and `strap_export` wrote in read-only).
- Publication gate (PLAN.md): binary-format readers held back pending EULA review.

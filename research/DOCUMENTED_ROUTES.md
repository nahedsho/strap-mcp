# Documented file / ASCII routes (complete catalog)

Every route STRAP 15 + BeamD 15 exposes through files, ASCII, or command-line —
mined from the shipped help (`stbatch.chm`, `strcm.chm`, `strap.chm`,
`appendix.chm`, `autostrap.chm`, `beamd.chm`, and the design-module helps).

Confidence: **Confirmed** (documented, with the exact format where shown).

---

## STRAP — build models (headless input)

| Route | Format | Source |
|---|---|---|
| Batch geometry | `REPLACE`/`ADD` + `/ JOINT COORDINATES` `/ RESTRAINTS` `/ PROPERTY NUMBER` `/ BEAM END RELEASES` `/ MEMBER INCIDENCES` `/ MATERIAL` `/ PROPERTY DEFINITION` `/ SPRINGS` `/ DUPLICATE A BLOCK` `/ UNITS force length` | appendix "Batch mode - geometry" |
| Batch loads | `ASCII` + title + `/ BEAM LOADS` `/ JOINT LOADS` `/ DISPLACEMENTS` `/ PRESSURE` `/ LOAD COMBINATIONS` `/ GLOBAL LOADS` + `/ END`…`/ END STATIC` | appendix "Batch mode - loads" |
| Batch combinations | `/ LOAD COMBINATIONS` in loads file, or `TITLE tit` + `lc f … G g` paste file | appendix "Batch mode - combinations" |
| GEOINnnn.DAT | `IGNORE`/`REPLACE`/`ADD` command log | appendix "GEOINnnn.DAT" |
| Command Mode | interactive command entry (same bodies, different headers) | `strcm.chm` |
| **Model Wizard** | parametric template: `/ INIT` `/ MENU` `/ DIMENSIONS` `/ CHECK` `/ PROP` `/ LOADS MENU` `/ COMMANDS` `/ LOAD COMMANDS`; `#int` `@real` `#(expr)` variables, `? var` conditionals → resolves to GEOIN/STAT | appendix "Wizard - Add new models" |
| Steel section table ASCII | fixed-column user-section import/export (`#` + type name + code 1-9/30 + `END`) | `stable.chm` "ASCII file format" |
| USERSECT.DAT | editable cold-formed shape definitions (NSEG/NPAR/IDB/…) | `stable.chm` "Cold formed section file" |

## STRAP — read results / data back (headless output)

| Route | Format | Source |
|---|---|---|
| STBatch report | `[SECTIONS]`/`[REPORT]`/`[END]` template language (`#IF/#LOOP/#SET/#DEFINE`, full parameter catalog) | `stbatch.chm` |
| BCF.DAT | steel buckling factors, fixed-column (`A6,I2,F9.1,1X,F9.1` + `10I5`), editor-editable | appendix "BCF.DAT" |
| ZIP tables | `stdstr.*` steel sections · `loadfct.*` load factors · `pattern.*` load patterns · `vehicles.*` vehicle loads · `udamps.*` damping — plain text inside renamed ZIPs | observed (installer) |

## STRAP — exports (geometry / results to other programs)

| Route | Content | Source |
|---|---|---|
| Create STAAD file | geometry only | `utilities.htm` |
| Create StruCAD / SDNF | geometry + beam end results | `utilities.htm` |
| SIX (Revit) | import geometry | `utilities.htm` |
| DXF | drawings (design modules, BeamD) | `beamd.chm`, `found.chm` |

## STRAP — configuration

| Route | Purpose | Source |
|---|---|---|
| STRAP.INI `[UTILITIES]` | add custom menu commands (e.g. run STBatch) | `utilities.htm` |
| STRAP.INI `[STBATCH]` | `VARn=value` variables | `stbatch.chm` |
| STRAP.INI `[MISC]` `Delimiter=` | delimited-table separator | `stbatch.chm` |

## STRAP — design modules (limited)

| Module | Input | Output |
|---|---|---|
| Column/wall (`colw.chm`) | interactive | saves `.CLM` (binary); no text export |
| Foundation (`found.chm`) | interactive + loads from STRAP | DXF graphic output |
| Steel design | interactive | no text export |

## BeamD — RC beam design/detailing

| Aspect | Status |
|---|---|
| Input | **none documented** (interactive only); beams arrive from STRAP concrete module as `Bnnn.BMD` + `BMPROJ.ATR` (binary) |
| Output `.PRN` | `Bnnn.PRN` — print-to-file text |
| Output `.RTF` | `Bnnn.RTF` — Word format |
| Output DXF | drawings |
| Output `.SRV` | Revit reinforcement file (all detailed beams) |
| Output bar schedule | via BARSW program |

## AutoSTRAP (DXF → STRAP)

Converts DXF drawings to STRAP models; can transfer beams to BeamD for
detailing (`autostrap.chm`).

---

## Not possible headless (documented gaps)

- Reading an existing model's **applied loads** (STATnnn.DAT is binary; STBatch
  exports only load *titles*).
- **Design results as text** (steel/concrete design, columns, walls, slabs) —
  display/print/DXF/binary-save only, no delimited/text export.
- **BeamD input** — no ASCII/CLI/API.

## Key implication (tempered)

The **Model Wizard format** is a documented parametric template language, but the
wizard is run by the **STRAP program itself**, which prompts for parameters and
then writes the resolved commands into GEOIN/STAT. STBatch does **not** read
wizard files. Using the format headlessly would mean writing our own template
filler to resolve `#var`/`@var` expressions — which adds little over the
geometry/loads builders, which already emit the command syntax directly. Treat
the wizard format as reference documentation for how STRAP's own parametric
models are structured, not as a first-class MCP route.

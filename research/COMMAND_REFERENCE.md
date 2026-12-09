# STRAP input-file reference (batch mode + command mode)

Sources: the manual's **"Batch mode"** chapters (appendix) and the **Command Mode
manual** (`strcm.chm`). Both use the *same command bodies*; they differ in the
**section header spellings**. STBatch's `GEOM`/`LOADS` files use the **batch-mode**
headers below — these are canonical for the MCP.

Confidence: **Confirmed** (read directly from the appendix + strcm.chm).

---

## Batch mode — geometry file (what `STBatch GEOM` reads)

First line `REPLACE` (or `ADD`; never `IGNORE`). Then command sections, each
introduced by a header on its own line. `;` starts a comment; no blank lines.

**Canonical headers** (from "Batch mode - geometry"):

| Header | Meaning |
|---|---|
| `/ JOINT COORDINATES` | nodes |
| `/ RESTRAINTS` | supports (and `RIGID` links) |
| `/ PROPERTY NUMBER` | assign property number → members |
| `/ BEAM END RELEASES` | member end releases |
| `/ MEMBER INCIDENCES` | beams / elements / solids |
| `/ MATERIAL` | named material refs + `VALUE …` user materials |
| `/ PROPERTY DEFINITION` | section definitions |
| `/ SPRINGS` | node springs |
| `/ DUPLICATE A BLOCK` | copy / translate / rotate |
| `/ UNITS force length` | model units |

The manual's example uses plural variants `/ PROPERTY NUMBERS` and `/ MATERIALS`;
the Command Mode dialect uses `/ PROPERTIES GROUPS`, `/ PROPERTIES TABLE`,
`/ MATERIALS TABLE`, `/ MEMBER RELEASES`, `/ DUPLICATE`. All appear to be
accepted (the parser reads leading letters); the MCP emits the canonical forms
above.

**2-D models:** put `COORD 2` as the first line under `/ JOINT COORDINATES`
(otherwise the program assumes three coordinates per node).

**Errors:** a format error exits with a message; errors go to `ERR1.LST`.

### Command bodies (same in both dialects)

```
/ JOINT COORDINATES
n1  x  y  [z]                                    single node
n1  x  y  z  TO  n2  x  y  z  [EQ|BY i|DIS d|MUL n|PROJ …]   generate
CYL X3 … CYL END                                 cylindrical
MULT n  N n  DX3 d  L range                       copy nodes

/ RESTRAINTS
X1  X2  X6  1  TO  7                             DOFs X1..X6, node list
RIGID  X1 X2 X3  list                            rigid links (command mode)

/ PROPERTY NUMBER
1  1  TO  28                                     property 1 → members 1..28
2  1  TO  4  13  TO  16

/ BEAM END RELEASES
MA  MB  13  TO  18

/ MEMBER INCIDENCES
m  ja  jb  [JC n3]  [ANGLE a]                    beam + local axis/beta
m1  TO  m2  ja  jb
QUAD / TRI / BEAM
GRID k1 k2  EL(E)EM ne  NODE n1  BY i1  BY i2  (DEL list)   mesh

/ MATERIAL
CONC                                             named material
STEEL
VALUE  name  E a1  (D a2) (PR a3) (TEMP a4)      user-defined material

/ PROPERTY DEFINITION
n  THICKNESS  t  (MAT mi)                        plate/shell
n  COMP  RECT  H2 h  H3 w                        computed rectangle
n  COMP  PIPE  H2 d  T1 t                        computed pipe
n  COMP  I/L/T/TUBE/CIRC …                       other computed
n  TAB  IPE  180  I2                             steel-table section
n  A  a  I  i                                    explicit area / inertia

/ SPRINGS
S3  3000.  1  TO  36

/ DUPLICATE A BLOCK
…                                               copy/translate/rotate
```

### Command-mode dialect headers (for reference / GEOINnnn.DAT)

`/ PROPERTIES GROUPS` = `/ PROPERTY NUMBER` · `/ PROPERTIES TABLE` =
`/ PROPERTY DEFINITION` · `/ MATERIALS TABLE` = `/ MATERIAL` ·
`/ MEMBER RELEASES` = `/ BEAM END RELEASES` · `/ DUPLICATE` = `/ DUPLICATE A BLOCK`.

---

## Batch mode — loads file (what `STBatch LOADS` reads)

File name `STATnnn.DAT`; first line `ASCII`; each load case: a **title line**,
then load sections, then `/ END`; the last case ends with `/ END STATIC`.

**Canonical headers** (from "Batch mode - loads"):

| Header | Meaning |
|---|---|
| `/ BEAM LOADS` | beam/member loads |
| `/ JOINT LOADS` | joint loads |
| `/ DISPLACEMENTS` | prescribed displacements |
| `/ PRESSURE` | element pressure |
| `/ LOAD COMBINATIONS` | combinations |
| `/ GLOBAL LOADS` | global (whole-structure) loads |

### Command bodies

```
/ BEAM LOADS
UNIF  GLOB  FX2  -2.0   B  11  TO  15          uniform, global FX2
U     GLOB  FX3  -20.   B  26  TO  35
SELF  X3    B    1  TO  30                     self-weight

/ JOINT LOADS
FX2  -0.8  N  10  TO  18
FX1                                             header form + value/node rows
1.0  N  2

/ DISPLACEMENTS
DX3  -0.01  N  1

/ PRESSURE
3.00  EL  1  TO  25
FX2  GLOB  -0.8  EL  1  TO  72

/ LOAD COMBINATIONS
1  1.4  3  1.6  G2  1.2                        case factors + group (G) factors

/ GLOBAL LOADS
…                                              concentrated/partial/patterned/rect
```

### Combination file (alternative, copy-paste route)

Combinations can also be defined in a standalone file imported by paste into
"Define/revise combinations": `TITLE tit` (optional), then
`lc1 f1 lc2 f2 … G1 fg1 …`.

---

## Keywords / codes

- **DOFs:** `X1 X2 X3` translations · `X4 X5 X6` rotations
- **Directions:** `FX1..3` force · `DX1..3` displacement · `S1..6` spring
- **Entities:** `N` node · `B` beam · `EL`/`E` element · `J` joint · `M` member
- **Axis:** `GLOB`/`GLOBAL` global · `L` local
- **Load kinds:** `UNIF`/`U` uniform · `SELF` self-weight · `CONC` concentrated
- **Generation:** `TO` range · `BY` step · `EQ` equal · `DIS` distance · `MUL`
  multiply · `PROJ` projection · `DEL` delete · `JC` local-axis node · `ANGLE`/`A` beta
- **Keywords may be abbreviated to the underlined/leading letters** (e.g. `SELF`→`S`, `BEAM`→`B`).
- **Free format:** ≥1 space between tokens; lists support `1 TO 6`, `3 TO 11 BY 2`, up to 50 items.

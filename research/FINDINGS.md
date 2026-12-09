# Findings — data-file study (session 1)

Provenance: byte-level readings of files shipped in the official trial installer
`ATIRINSTALL_15.4.0.8_student`. Confidence: **Confirmed** (observed directly) /
**Likely** / **Unverified**.

> Scope note: the `.par` files below are **default settings files**, not beam
> data. The files that actually matter for BeamD — `Bnnn.BMD` and `BMPROJ.ATR` —
> only exist on a real install once STRAP is used, so **they remain unstudied**
> (BeamD input is still unsolved).

| ID | Finding | Source | Confidence |
|---|---|---|---|
| E-02 | `bmproj.par` (87,864 B) is a binary composite of default settings: fixed header (`C:\BEAMD`, `EAMCW.exe`, title `Beam defaults`), then repeating **84-byte "Level" records** (`Level 3.00 : C1 C2 C3 C4 C5`, …), plus a STRAP-side block with punching-shear defaults. | `strap\bmproj.par` | Likely (structure), Confirmed (stride/offsets) |
| E-03 | `beamd.par` (2,423 B) is a packed binary defaults file: version `10.0x`, concrete grade `B30` @0xEC, IEEE-754 LE floats, a 370-step u16 table, `-99` int16 sentinel, length-prefixed strings. | `strap\beamd.par` | Likely (structure), Confirmed (encodings/anchors) |
| E-07 | `cross.ini`, `dxf.ini`, `wallimp.ini` are plain text (INI / DXF template). | `strap\*.ini` | Confirmed |
| E-08 | The real Track E targets (`.BMD`, `STATnnn.DAT`, results files) are **not present** in the installer — the programs are still packed in `.zip` installers and have not been run. | installer layout | Confirmed |
| E-09 | `beamd.par` and `bmproj.par` are binary parameter blocks, not editable text. | `strap\*.par` | Confirmed |
| E-10 | Region-suffixed data tables (`stdstr.*`, `loadfct.*`, `pattern.*`, `vehicles.*`, `bcf.*`, `udamps.*`) are **ZIP archives with renamed extensions** whose members are **plain text** (steel sections, load factors, load patterns, vehicle loads, steel buckling factors, damping). Directly readable via `zipfile`. | unzipped & inspected | Confirmed |
| E-12 | `proptab*.por` / `proptabu.jap` are ZIP archives whose single member (`PROPTAB5.DAT`) is **binary** — property tables are binary even inside the zip. | unzipped `proptab5.por` | Likely |

## Draft specs

Gated, in `trackE/NOT_FOR_PUBLICATION/`:
- `bmproj.par.spec.md`
- `beamd.par.spec.md`

These describe **default settings only**, not beam data. They are **not for
publication** and are subject to legal review before any code or documentation
outside this folder references their field-level detail.

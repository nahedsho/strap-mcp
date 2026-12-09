# Track B — STBatch test kit (for the machine with a licensed STRAP)

Run these on the machine where STRAP 15 is installed and licensed. Everything is
headless: `stbatch <run_file>` from a Command Prompt, no GUI.

## Setup

1. Copy the `sample/` folder to a working folder on the STRAP machine.
2. Find `STBatch.exe` in the STRAP install folder.
3. Open a Command Prompt, `cd` into the working folder, and run
   `"<path>\STBatch.exe" run_b1.dat`.

## The tests

| ID | What to do | What to record |
|---|---|---|
| **B1** | Run `run_b1.dat` (MODEL NEW 2D frame: GEOM + LOADS + SOLVE + REPORT). | Does the model appear in STRAP's model list? Which model number? Did `out.csv` appear? |
| **B2** | Repeat B1 while the STRAP GUI is open, first with the same model, then a different one. | Any conflict/lock? Does STBatch wait? |
| **B3** | Run `run_b3.dat` (GEOM points at `bad.geom` with a bad node line). | Exit code; the error file name (`ERR1.LST` vs `ERRnnn.LST`) and its contents. |
| **B4** | Add `#SET UNITS LENGTH CM` to `frame2d.report`; re-run B1. | Do output values change units? What are the model's own units? |
| **B5** | Build a model with beams + elements + solids + springs + a combination, then run a report using every `#LOOP` type and every `NEEDS` option (`BRESULT FORCES/DEFLECT/AXIAL`, `ERESULT …`, `SOLRESUL …`). | Which loops emit data, which are empty, any errors. |
| **B6** | After B1, open `run_b6.dat` and replace `MODEL 1` with the model number B1 created. It points `GEOM` at `add.geom` (first line `ADD`: adds node 13 and member 16) and re-solves. | Does it edit the existing model (same model number)? |
| **B7** | Solve a small, medium, and large model; time each. | Wall-clock solve time for each size. |
| **B8** | Make a run file with `REPORT frame2d.report *.csv prompt title` (the `*.ext` form) instead of a fixed name. | Does a file-name dialog open? (Confirms fixed names are required for headless.) |

## What each run must record

- The **exit code** (`echo %ERRORLEVEL%` after the run).
- The **full list of files created/modified** in the folder (names + sizes).
- Any **`ERR*.LST`** file contents.
- Whether **any GUI window/dialog appeared**.
- The **model number** assigned to a `MODEL NEW` run.

## Extra checks

- **Header spelling tolerance** — try `/ PROPERTIES GROUPS` instead of
  `/ PROPERTY NUMBER`, `/ MATERIALS` instead of `/ MATERIAL`, `/ COMBINATION`
  instead of `/ LOAD COMBINATIONS`. Which spellings does STBatch accept?
- **2D vs 3D** — run `frame2d.geom` with and without the `COORD 2` line; compare.
- **Path with spaces** — put the working folder under a path containing a space
  and use `MODEL ... DIR "<path with space>"` (quoted and unquoted). Does it break?

Attach all input files, output files, and a short notes file per run.

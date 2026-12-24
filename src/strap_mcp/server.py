"""The strap-mcp MCP server.

Registers tools for ATIR's products (STRAP, AutoSTRAP, CroSec, steel tables,
BeamD/ColW/Found settings) that work through files and STBatch only. Every tool
honours the safety flags in :class:`~strap_mcp.config.Config` (``read_only`` /
``dry_run``). File tools refuse licence/protection files
(:func:`strap_mcp.licence.guard_path`).

Run with ``strap-mcp`` (console script) or ``python -m strap_mcp``. The server
speaks MCP over stdio (default for Claude Desktop / MCP clients).
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from . import __version__, jobs, licence
from .atirini import (
    COMMAND_SECTIONS,
    DOCUMENTED,
    PRECEDENCE_NOTE,
    PROGRAM_FILES,
    SensitiveEntryError,
    delimiter_from_ascii,
    read_ini,
    write_ini,
)
from .autostrap import audit_dxf, parse_dxf
from .config import Config
from .cros import evaluate_shape, find_shape, read_catalog
from .dxf2strap import Options as ConvertOptions
from .dxf2strap import _scale_factor, analyse, build_model, suggest_roles
from .dxf2strap import convert as convert_drawing
from .dxfgeom import read_drawing
from .geoin import read_geoin
from .geometry import (
    VERIFIED_MODEL_TYPES,
    Copy,
    Element,
    GeometryFile,
    Joint,
    Material,
    Member,
    Property,
    Release,
    Restraint,
    Spring,
)
from .lenient import describe_errors
from .loads import (
    BeamLoad,
    Combination,
    GlobalLoad,
    JointLoad,
    LoadsFile,
    Pressure,
    SupportDisplacement,
)
from .modelfiles import apply_to_model
from .report import ReportTemplate, full_model_template
from .results import parse_report
from .solutioncheck import check_solution, explain
from .solvediag import diagnose_solve
from .solvehost import find_solver, solve_hosted
from .solvewatch import watch_solver
from .stbatch import (
    ReportSpec,
    RunFile,
    crash_text,
    parse_run_file,
    run_solve_then_reports,
    running_strap_programs,
    solve_checks,
    stop_live,
)
from .steeltab import (
    SHAPE_CODES,
    ColdFormedShape,
    SteelSection,
    SteelType,
    item_names,
    parse_ascii,
    read_usersect,
    render_ascii,
)
from .strapresults import (
    BEAM_FIELDS,
    combine,
    design_tables,
    envelope,
    parse_combinations,
    parse_results,
    reaction_sums,
    results_template,
    strap_paste_text,
)
from .verify import EXPORTS, export_run_file, run_verification

server = MCPServer(
    name="strap-mcp",
    version=__version__,
    instructions=(
        "Community MCP server for ATIR software (STRAP, AutoSTRAP, CroSec, steel "
        "tables, BeamD/ColW/Found settings). Headless and file-based: it converts "
        "layered DXF plans into STRAP models, builds batch geometry/load files, "
        "STBatch run files and report templates, runs STBatch, reads model files, "
        "computes section properties and edits documented settings files. No GUI "
        "automation. Not affiliated with ATIR. It never opens licence files or the "
        "registry. "
        "Engineering results must be checked by a qualified engineer."
    ),
)

_MODEL_FILE_RE = re.compile(r"(?:GEOM|GEOIN|STAT|RESLT|FORCE|COMB)(\d{3})\.DAT", re.IGNORECASE)


def _cfg() -> Config:
    return Config.from_env()


def _resolve_dir(path: str | None) -> Path:
    return Path(path) if path else _cfg().model_dir


JsonList = str | list | dict | None


def _as_list(value: JsonList, what: str = "items") -> list:
    """Accept a JSON string, a list, a single object, or nothing."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{what}: not valid JSON ({exc.msg} at char {exc.pos})") from exc
    if isinstance(value, dict):
        return [value]
    if not isinstance(value, list):
        raise ValueError(f"{what}: expected a list, got {type(value).__name__}")
    return value


def _json_list(value: JsonList, model_cls):
    items = _as_list(value, model_cls.__name__)
    if model_cls in (str, dict):
        return items
    out = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"{model_cls.__name__} item {i}: expected an object, got {item!r}. "
                             f"Accepted fields: {model_cls.accepted_fields()}")
        try:
            out.append(model_cls(**item))
        except ValidationError as exc:
            raise ValueError(describe_errors(model_cls, exc, f"item {i}")) from exc
    return out


def _friendly(fn):
    """Return input problems as {ok: False, error: ...} instead of raising."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        try:
            return fn(*args, **kwargs)
        except ValidationError as exc:
            return {"ok": False, "error": "; ".join(e["msg"] for e in exc.errors())}
        except (ValueError, KeyError, TypeError) as exc:
            msg = f"missing field {exc}" if isinstance(exc, KeyError) else str(exc)
            return {"ok": False, "error": msg}
    return wrapper


def _write_generated(path: Path, text: str) -> bool:
    """Write a generated batch file unless read_only is set; returns whether written."""
    if _cfg().read_only:
        return False
    path.write_text(text, encoding="ascii", newline="\r\n")
    return True


def _workspace(model_dir: Path) -> Path:
    """The folder for generated files: the model working folder itself, so that
    STBatch (run with ``cwd=<model_dir>``) resolves GEOM/LOADS/report file
    basenames correctly."""
    model_dir.mkdir(parents=True, exist_ok=True)
    return model_dir


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
@server.tool(description="Report whether STRAP/STBatch/BeamD were found and the current safety settings.")
def strap_health() -> dict:
    return {"version": __version__, **_cfg().status(),
            "solve_tools": ["strap_run with SOLVE (builds with STBatch, solves with SOLVE1 as "
                            "the STRAP GUI does)", "strap_solve_hosted (solve a built model)"]}


@server.tool(description=(
    "List STRAP models in a folder by scanning for model data files "
    "(GEOMnnn.DAT, STATnnn.DAT, ...)."
))
def strap_list_models(model_dir: str | None = None) -> dict:
    directory = _resolve_dir(model_dir)
    found: dict[int, list[str]] = {}
    try:
        entries = sorted(directory.iterdir())
    except OSError as exc:
        return {"model_dir": str(directory), "error": str(exc), "models": []}
    for entry in entries:
        m = _MODEL_FILE_RE.match(entry.name)
        if m:
            found.setdefault(int(m.group(1)), []).append(entry.name)
    models = [{"number": n, "files": sorted(files)} for n, files in sorted(found.items())]
    return {"model_dir": str(directory), "count": len(models), "models": models}


@server.tool(description=(
    "Read a STRAP geometry command file: a model's GEOINnnn.DAT (STRAP's text log "
    "of every geometry command, the readable source of truth for its geometry) or "
    "any batch GEOM file. Give 'path', or 'model' number (+ model_dir). Returns a "
    "summary (headers, joint/member counts) and, with include_lines, the sections "
    "(paged: max_lines per call, continue with next_offset)."
))
def strap_read_geoin(path: str | None = None, model: int | None = None,
                     model_dir: str | None = None, include_lines: bool = False,
                     max_lines: int = 400, offset: int = 0) -> dict:
    if path:
        target = Path(path)
    elif model is not None:
        target = _resolve_dir(model_dir) / f"GEOIN{model:03d}.DAT"
    else:
        return {"error": "give 'path' or 'model'"}
    try:
        target = licence.guard_path(target)
        geo = read_geoin(target)
    except licence.ProtectedFileError as exc:
        return {"error": str(exc)}
    except OSError as exc:
        return {"error": str(exc), "path": str(target)}
    out = {"path": str(target), "summary": geo.summary()}
    if include_lines:
        # header-only commands (/ UNITS ...) take one slot with no line
        flat = [(i, sec.header, sec.canonical, ln) for i, sec in enumerate(geo.nonempty())
                for ln in (sec.lines or [None])]
        window = flat[offset:offset + max_lines]
        sections: list[dict] = []
        last = None
        for i, header, canonical, ln in window:
            if i != last:
                sections.append({"header": header, "canonical": canonical, "lines": []})
                last = i
            if ln is not None:
                sections[-1]["lines"].append(ln)
        out.update(total_lines=len(flat), offset=offset, returned_lines=len(window))
        if offset + max_lines < len(flat):
            out["truncated"] = True
            out["next_offset"] = offset + max_lines
        out["sections"] = sections
    return out


@server.tool(description=(
    "Turn a model's GEOINnnn.DAT (or any geometry log) into a batch geometry file "
    "that rebuilds the whole model: every session in order, comments dropped, first "
    "line REPLACE, the model type line (e.g. MODEL GRID) kept. Use this instead of "
    "re-typing GEOIN lines when copying or rebuilding a model; then run it with "
    "'MODEL NEW <title>' + 'GEOM <output_name>'. Give 'path', or 'model' (+ model_dir); "
    "the file is written to model_dir (or output_dir)."
))
def strap_geoin_to_geometry(path: str | None = None, model: int | None = None,
                            model_dir: str | None = None, output_dir: str | None = None,
                            output_name: str = "geom_from_geoin.dat") -> dict:
    if path:
        target = Path(path)
    elif model is not None:
        target = _resolve_dir(model_dir) / f"GEOIN{model:03d}.DAT"
    else:
        return {"ok": False, "error": "give 'path' or 'model'"}
    if Path(output_name).name != output_name or " " in output_name:
        return {"ok": False, "error": "output_name must be a plain file name without spaces"}
    try:
        geo = read_geoin(licence.guard_path(target))
    except licence.ProtectedFileError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "path": str(target)}
    text = geo.replay()
    out_path = _workspace(_resolve_dir(output_dir or model_dir)) / output_name
    written = _write_generated(out_path, text)
    result = {"ok": True, "source": str(target), "path": str(out_path), "written": written,
              "summary": geo.summary(), "lines": text.count("\n")}
    if geo.model_type is None:
        result["note"] = ("no MODEL line in this log: STRAP will read the file as a SPACE "
                          "model. If the original is a grid/slab model, add MODEL GRID.")
    return result


@server.tool(description=(
    "Render a STRAP batch geometry file (GEOINnnn.DAT / Command Mode grammar). "
    "Pass JSON arrays of typed items (joints/members/restraints/materials/"
    "properties/springs/releases/copies/rotations) and/or raw 'sections' "
    "[{header, lines}] for full command control (ranges, meshes, rigid links). "
    "Properties: kind RECT|PIPE|TAB|THICK|A, or kind='COMP' with shape "
    "RECT|L|T|I|PIPE|TUBE|CIRC|U and dims {H2,H3,T1..T5,L1..L3} (+ j, sf, sf2, "
    "sf3, rotate, mat); property_units e.g. 'CM'. copies: [{ref_node, to:[x,y,z] "
    "or to_node, elem_inc, node_inc, nodes}]. rotations: [{beta, members}]. "
    "Each list may be a JSON array or a JSON string. Field names: joints "
    "{no, x, y, z}; members {no, ja, jb, jc?, angle?}; elements {no, nodes}: 4 nodes "
    "= QUAD in STRAP's order (x0,y0) (x1,y0) (x0,y1) (x1,y1), 3 nodes = TRIANGLE; "
    "restraints {codes "
    "['X1'..'X6'] or 'X1 X2 X3', nodes [1, '5 TO 9']}; materials {name, e?, "
    "density?, pr?}; properties {no, kind, ...}; property_groups ['1 1 TO 10']. "
    "model_type: a REPLACE file is read as a SPACE model unless you give one; "
    "use 'GRID' for slabs/grids in the X1-X2 plane (as STRAP logs 'MODEL GRID'). "
    "When rebuilding from GEOIN, copy its summary.model_type. "
    "Returns text + path, or {ok: false, error} naming the bad field."
))
@_friendly
def strap_render_geometry(
    mode: str = "REPLACE",
    coord2d: bool = False,
    model_type: str | None = None,
    joints: JsonList = None,
    members: JsonList = None,
    elements: JsonList = None,
    restraints: JsonList = None,
    materials: JsonList = None,
    properties: JsonList = None,
    property_groups: JsonList = None,
    springs: JsonList = None,
    releases: JsonList = None,
    copies: JsonList = None,
    rotations: JsonList = None,
    property_units: str | None = None,
    sections: JsonList = None,
    model_dir: str | None = None,
) -> dict:
    directory = _resolve_dir(model_dir)
    geom = GeometryFile(mode=mode)

    geom.add_joints(_json_list(joints, Joint), coord2d=coord2d, model_type=model_type)
    geom.add_members(_json_list(members, Member), _json_list(elements, Element))
    geom.add_restraints(_json_list(restraints, Restraint))
    geom.add_materials(_json_list(materials, Material))
    geom.add_properties(_json_list(properties, Property), units=property_units)
    geom.add_springs(_json_list(springs, Spring))
    geom.add_releases(_json_list(releases, Release))
    geom.add_copies(_json_list(copies, Copy))
    geom.add_member_rotations([(r["beta"], _as_list(r["members"], "rotations.members")
                                if not isinstance(r["members"], (str, int)) else [r["members"]])
                               for r in _json_list(rotations, dict)])
    geom.add_property_groups([str(x) for x in _json_list(property_groups, str)])
    for raw in _json_list(sections, dict):
        geom.section(raw["header"], _as_list(raw.get("lines"), "sections.lines")
                     if not isinstance(raw.get("lines"), str) else raw["lines"])

    text = geom.render()
    path = _workspace(directory) / "geom_in.dat"
    warnings: list[str] = []
    if mode.upper() == "REPLACE" and not model_type and " MODEL " not in f" {text.upper()}":
        warnings.append("no model_type: STRAP reads a REPLACE file as a SPACE model; slabs or "
                        "grids on pinned supports are then unstable and SOLVE gives no results. "
                        "Pass model_type='GRID' for those.")
    elif model_type and model_type.strip().upper() not in VERIFIED_MODEL_TYPES:
        warnings.append(f"model_type {model_type.upper()!r} is not verified (only "
                        f"{sorted(VERIFIED_MODEL_TYPES)} has been seen in STRAP's own GEOIN)")
    return {"text": text, "path": str(path), "written": _write_generated(path, text),
            "mode": mode, "coord2d": coord2d, "model_type": model_type, "warnings": warnings}


@server.tool(description=(
    "Render a STRAP batch load file (ASCII + load cases + / END STATIC). "
    "beam_loads items: {kind 'UNIF'|'CONC'|..., direction 'FX3', magnitude, "
    "global_axis, members [ids or 'a TO b'] or a single 'a TO b' string}. "
    "Pass a JSON array of load cases: each has 'title' plus optional "
    "beam_loads/joint_loads/displacements/pressures/combinations/global_loads. "
    "pressures items: {magnitude, elements ['163 TO 1304'], direction 'FX3P', "
    "global_axis}; for gravity on slabs set direction 'FX3P' and global_axis true "
    "(STRAP itself writes 'FX3P GL'): local pressure follows each element's normal, "
    "which flips with the node order. Point/partial beam loads: kind 'P' or 'DIST' "
    "with values [a1..an] and positions [d1..dn] (XP: d1 from JA, then lengths "
    "between points), e.g. {kind:'P', global_axis:true, values:[-2], positions:[1.5], "
    "members:[1]}. global_loads: [{magnitude, corners:[[x1,y1],[x2,y2],[x3,y3]] "
    "(corner, base-line end, height-line end), apply:'BEAM'|'ELEM'|'JOINT'}] - with "
    "BEAM, STRAP itself distributes the area load to the surrounding beams - or raw "
    "command strings. "
    "Returns text + path."
))
@_friendly
def strap_render_loads(cases_json: JsonList = None, model_dir: str | None = None) -> dict:
    directory = _resolve_dir(model_dir)
    raw = _as_list(cases_json, "cases_json")

    loads = LoadsFile()
    for item in raw:
        if not isinstance(item, dict) or "title" not in item:
            raise ValueError("each load case needs a 'title' (plus optional beam_loads, "
                             "joint_loads, displacements, pressures, combinations, global_loads)")
        case = loads.add_case(item["title"])
        if item.get("beam_loads"):
            loads.beam_loads(case, _json_list(item["beam_loads"], BeamLoad))
        if item.get("joint_loads"):
            loads.joint_loads(case, _json_list(item["joint_loads"], JointLoad))
        if item.get("displacements"):
            loads.displacements(case, _json_list(item["displacements"], SupportDisplacement))
        if item.get("pressures"):
            loads.pressures(case, _json_list(item["pressures"], Pressure))
        for comb in _as_list(item.get("combinations"), "combinations"):
            loads.combination(case, Combination(**comb))
        if item.get("global_loads"):
            raw_gl = item["global_loads"]
            raw_gl = [raw_gl] if isinstance(raw_gl, str) else _as_list(raw_gl, "global_loads")
            if all(isinstance(g, dict) for g in raw_gl):
                loads.global_loads(case, [GlobalLoad(**g) for g in raw_gl],
                                   axis=item.get("global_axis", "X3"),
                                   level=item.get("global_level"))
            else:
                loads.add(case, "/ GLOBAL LOADS", [str(g) for g in raw_gl])

    text = loads.render()
    path = _workspace(directory) / "loads_in.dat"
    out = {"text": text, "path": str(path), "written": _write_generated(path, text)}
    if any(item.get("combinations") for item in raw if isinstance(item, dict)):
        out["warnings"] = [
            "Seen live: STRAP creates the load case but applies ZERO load when "
            "'/ LOAD COMBINATIONS' comes from an ASCII loads file. Define combinations in "
            "STRAP Results instead (manual 12.1.6.3): paste 'TITLE <name>' and "
            "'<case> <factor> <case> <factor> ...' lines in 'Define/revise combinations'."]
    return out


@server.tool(description=(
    "Render a STBatch run file. model is CURRENT, NEW or a model number; "
    "solve=true instructs STBatch to solve; reports: list of [report_file, output_file] "
    "pairs, {report_file, output_file} objects, or 'report_file output_file' strings. "
    "Always give a fixed output file name (a '*.ext' name opens a file dialog)."
))
@_friendly
def strap_render_run_file(
    model: str = "CURRENT",
    title: str | None = None,
    directory: str | None = None,
    geom: str | None = None,
    loads: str | None = None,
    solve: bool = False,
    reports: JsonList = None,
    model_dir: str | None = None,
) -> dict:
    base = _resolve_dir(model_dir)
    rep_specs = []
    for r in _as_list(reports, "reports"):
        if isinstance(r, dict):
            rep_specs.append(ReportSpec(report_file=r["report_file"], output_file=r["output_file"]))
        elif isinstance(r, (list, tuple)) and len(r) == 2:
            rep_specs.append(ReportSpec(str(r[0]), str(r[1])))
        elif isinstance(r, str) and len(r.split()) == 2:
            rep_specs.append(ReportSpec(*r.split()))
        else:
            raise ValueError(f"report {r!r}: give [report_file, output_file]")
    run = RunFile(
        model=model,
        title=title,
        directory=directory,
        geom=geom,
        loads=loads,
        solve=solve,
        reports=rep_specs,
    )
    text = run.render()
    path = _workspace(base) / "run.dat"
    return {"text": text, "path": str(path), "written": _write_generated(path, text)}


@server.tool(description=(
    "Render a STBatch report template. selection='full' returns a preset that "
    "dumps nodes/materials/properties/beams/loads/results as delimited rows."
))
def strap_render_report(selection: str = "full", model_dir: str | None = None) -> dict:
    directory = _resolve_dir(model_dir)
    template = full_model_template() if selection == "full" else ReportTemplate()
    text = template.render()
    path = _workspace(directory) / "report.dat"
    return {"text": text, "path": str(path), "written": _write_generated(path, text)}


@server.tool(description=(
    "Run STBatch on a run file. Waits for the whole job (STBatch is a GUI program "
    "and the solution continues in other STRAP processes), then reports status: "
    "completed (every REPORT output and, with SOLVE, result files exist), failed "
    "(missing outputs or ERR*.LST - text included), stalled (nothing progressing: "
    "usually a STBatch message box waiting for a click - look at the screen), "
    "timeout, or refused (pre-check failed: missing input files or a dialog-opening "
    "'*.ext' report). REPORT lines after SOLVE are run as a second STBatch call "
    "once the solution has finished (STBatch would start them while the solver is "
    "still running). Runs in the background: if not finished within wait_s it "
    "returns status 'running' + job_id; continue with strap_job_status. One run at "
    "a time. Before a SOLVE it refuses (with the reason) when STRAP is open, when an "
    "interrupted solution backup MATRXnnn.DAT would make STRAP ask 'Resume solution' "
    "(clear_solver_backup=true renames it), or when ZZMODEL.DIR is missing. Honours "
    "read_only/dry_run."
))
def strap_run(run_file_text: str, model_dir: str | None = None, wait_s: float = 45,
              clear_solver_backup: bool = False) -> dict:
    prepared = _prepare_run(run_file_text, model_dir, clear_solver_backup)
    if "run_path" not in prepared:
        return prepared
    return jobs.launch("strap_run", lambda: {**_run_now(prepared["run_path"], prepared["directory"]),
                                             "actions": prepared["actions"]}, wait_s)


def _results_payload(csv_path: Path, combos: list[dict]) -> dict:
    r = parse_results(csv_path.read_text(errors="replace"), _cfg().delimiter)
    r.require_rows()
    out: dict = {
        "load_cases": r.loads,
        "rows_are": "STRAP combinations" if r.by_combination else "load cases",
        "combinations_in_strap": r.combinations,
        "reaction_sums": reaction_sums(r),
        "counts": {"reaction_rows": len(r.reactions), "beam_rows": len(r.beam_ends),
                   "deflection_rows": len(r.deflections), "element_rows": len(r.elements),
                   "unparsed_rows": r.skipped_rows},
        "output_file": str(csv_path),
    }
    if r.remarks():
        out["warnings"] = r.remarks()
    if combos:
        combined = combine(r, combos)
        out["combinations"] = {k: {kk: v[kk] for kk in ("factors", "reaction_sum")}
                               for k, v in combined.items()}
        out["envelope"] = envelope(combined)
        out["strap_paste_text"] = strap_paste_text(combos)
        out["note"] = ("combinations computed here by superposition of the load cases "
                       "(linear models only); paste strap_paste_text in STRAP Results to "
                       "have STRAP show the same combinations")
    return out


@server.tool(description=(
    "Read the results of a model solved in STRAP (RESLTnnn.DAT present) with one "
    "STBatch REPORT run (no solve): reactions and their sums per load case, beam end "
    "forces (JA and JB), node deflections, optionally slab element moments. "
    "combinations_json: [{name, factors: {case: factor}}] or STRAP lines like "
    "'1 1.4 2 1.6' - computed here by superposition (STRAP ignores combinations in an "
    "ASCII loads file), with a beam-force envelope and the text to paste in STRAP "
    "Results. length_unit/weight_unit (e.g. M, KN) set the report units "
    "(#SET UNITS). ok=false with 'error' when the report crashed or is empty, or when the "
    "solution itself is not usable (solution_check): do not use the numbers then. "
    "Background job; STRAP must be closed."
))
@_friendly
def strap_read_results(model: int = 1, model_dir: str | None = None,
                       combinations_json: JsonList = None, beams: bool = True,
                       deflections: bool = True, elements: bool = False,
                       length_unit: str | None = None, weight_unit: str | None = None,
                       wait_s: float = 45) -> dict:
    directory = _resolve_dir(model_dir)
    combos = parse_combinations(_as_list(combinations_json, "combinations_json"))
    if not (directory / f"RESLT{model:03d}.DAT").is_file() and not _cfg().dry_run:
        return {"ok": False, "error": f"model {model} has no results (RESLT{model:03d}.DAT) in "
                                      f"{directory}: solve it in STRAP first"}
    rpt = _workspace(directory) / "mcp_results.rpt"
    rpt.write_text(results_template(beams, deflections, elements, length_unit, weight_unit),
                   encoding="ascii", newline="\r\n")
    out_name = f"mcp_results_{model:03d}.csv"
    prepared = _prepare_run(f"MODEL {model}\nREPORT {rpt.name} {out_name}\nEND\n", model_dir)
    if "run_path" not in prepared:
        return prepared

    def work() -> dict:
        run = _run_now(prepared["run_path"], prepared["directory"])
        csv_path = prepared["directory"] / out_name
        # Judge the solution as well: STRAP reports a meaningless one without complaint.
        check = check_solution(prepared["directory"], model)
        run["solution_check"] = check
        errors = []
        if check["status"] == "invalid":
            errors.append(explain(check))
        elif explain(check):
            run["problems"] = [*run.get("problems", []), explain(check)]
        if crash_text(run.get("returncode")):
            errors.append(f"STBatch crashed ({crash_text(run['returncode'])}) while writing the "
                          "report: its rows may be missing or incomplete")
        payload: dict = {}
        if not csv_path.is_file():
            errors.append("the report run wrote no output file")
        elif out_name in run.get("missing_outputs", []):
            errors.append(f"the report run wrote no output file ({out_name} in the model folder "
                          "is from an earlier run and was not read)")
        else:
            try:
                payload = _results_payload(csv_path, combos)
            except ValueError as exc:
                errors.append(str(exc))
        if errors:
            return {**run, **payload, "ok": False, "error": "; ".join(errors),
                    "status": "failed" if run["status"] == "completed" else run["status"]}
        return {**run, **payload}

    return jobs.launch("strap_read_results", work, wait_s)


@server.tool(description=(
    "Parse a results file written earlier by strap_read_results (or any report made "
    "with its template) and combine load cases - no STRAP needed. Same "
    "combinations_json as strap_read_results."
))
@_friendly
def strap_combine_results(output_file: str, combinations_json: JsonList = None) -> dict:
    path = licence.guard_path(Path(output_file))
    if not path.is_file():
        return {"ok": False, "error": f"{path} not found"}
    return {"ok": True, **_results_payload(path, parse_combinations(
        _as_list(combinations_json, "combinations_json")))}


@server.tool(description=(
    "Tables for BEAMD / ColW / Found from a results file (strap_read_results) and the "
    "beamd_lines.json written by autostrap_convert: reactions per column (support "
    "node) per load case and combination, and beam end forces placed along each "
    "continuous BEAMD beam with min/max M2, M3 and max |V|. combinations_json as in "
    "strap_read_results. Writes columns_reactions.csv and beam_forces.csv next to the "
    "results file. No STRAP needed."
))
@_friendly
def strap_design_tables(results_file: str, beamd_file: str,
                        combinations_json: JsonList = None) -> dict:
    res_path, bd_path = licence.guard_path(Path(results_file)), licence.guard_path(Path(beamd_file))
    for f in (res_path, bd_path):
        if not f.is_file():
            return {"ok": False, "error": f"{f} not found"}
    r = parse_results(res_path.read_text(errors="replace"), _cfg().delimiter)
    combos = parse_combinations(_as_list(combinations_json, "combinations_json"))
    tables = design_tables(r, json.loads(bd_path.read_text(encoding="utf-8")), combos)
    if _cfg().read_only:
        return {"ok": True, **tables, "note": "read_only mode: CSV files not written"}
    folder = res_path.parent
    col_lines = ["column,node,load,R1,R2,R3,R4,R5,R6"]
    for c in tables["columns"]:
        for label, vals in c["reactions"].items():
            col_lines.append(",".join([c["name"], str(c["node"]), f'"{label}"'] + [f"{v:g}" for v in vals]))
    beam_lines = ["beam,level,load,member,end,at_m,AX,V2,V3,MT,M2,M3"]
    for b in tables["beams"]:
        for label, res in b["results"].items():
            for pt in res["points"]:
                beam_lines.append(",".join([b["name"], b["level"], f'"{label}"', str(pt["member"]),
                                            pt["end"], f'{pt["at_m"]:g}']
                                           + [f'{pt[k]:g}' for k in BEAM_FIELDS]))
    (folder / "columns_reactions.csv").write_text("\n".join(col_lines) + "\n", encoding="utf-8")
    (folder / "beam_forces.csv").write_text("\n".join(beam_lines) + "\n", encoding="utf-8")
    return {"ok": True, **tables, "files": [str(folder / "columns_reactions.csv"),
                                            str(folder / "beam_forces.csv")]}


def _prepare_run(run_file_text: str, model_dir: str | None,
                 clear_solver_backup: bool = False) -> dict:
    """Gates + run file. Returns {run_path, directory} or the refusal / dry-run dict."""
    cfg = _cfg()
    directory = _resolve_dir(model_dir)
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to run STBatch."}
    if not cfg.stbatch_available and not cfg.dry_run:     # dry run needs no STRAP
        return {
            "ok": False,
            "error": (
                "STBatch.exe not found. Install STRAP and set STRAP_HOME (or STRAP_PATH) "
                "to the install folder."
            ),
        }
    busy = jobs.active()
    if busy:
        return {"ok": False, "status": "busy", "job_id": busy.id,
                "error": f"STBatch job {busy.id} is still running; check it with "
                         "strap_job_status before starting another run."}

    run_path = _workspace(directory) / "run.dat"
    run_path.write_text(run_file_text, encoding="ascii", newline="\r\n")

    if cfg.dry_run:
        return {"ok": True, "dry_run": True, "run_file": str(run_path),
                "note": "dry_run enabled; STBatch was NOT executed."}

    plan = parse_run_file(run_file_text)
    home = Path(plan.model_dir) if plan.model_dir else directory
    problems, actions = solve_checks(plan.model, plan.solve, home, cfg.strap_dir,
                                     clear_solver_backup)
    if problems:
        return {"ok": False, "status": "refused", "problems": problems, "actions": actions,
                "run_file": str(run_path)}
    return {"run_path": run_path, "directory": directory, "actions": actions}


def _run_now(run_path: Path, directory: Path) -> dict:
    """Run STBatch and wait (called inside a background job)."""
    cfg = _cfg()
    result = run_solve_then_reports(run_path, cfg.stbatch_exe, cwd=directory,
                                    timeout_s=cfg.timeout_s, **cfg.runner_options())
    summary = result.summary()
    # error_text holds only error files written by this run, not stale ones.
    summary["model_dir"] = str(directory)
    return summary


@server.tool(description=(
    "Result of a background STBatch job (strap_run, strap_solve_and_report, "
    "strap_export, strap_verify_install). Waits up to wait_s; returns the final "
    "result, or status 'running' with elapsed time and the STRAP processes still "
    "open. Without job_id: the latest job."
))
def strap_job_status(job_id: str | None = None, wait_s: float = 45) -> dict:
    job = jobs.get(job_id)
    if job is None:
        return {"ok": False, "error": f"no such job: {job_id}" if job_id else "no jobs yet"}
    return jobs.wait(job, wait_s)


@server.tool(description=(
    "Stop the STRAP processes that the running (or stalled) STBatch job of this MCP "
    "started - nothing else. Use it only when the user agrees, e.g. after a "
    "'stalled' result: a STRAP message box may hold the error text, so ask the user "
    "to read it first. Unsaved work in those processes is lost."
))
def strap_stop_job() -> dict:
    stopped = stop_live()
    if not stopped:
        return {"ok": True, "stopped": [], "note": "no STRAP process of this MCP is running"}
    return {"ok": all(s["stopped"] for s in stopped), "stopped": stopped}


@server.tool(description=(
    "Apply a batch geometry file and/or an ASCII loads file to an EXISTING STRAP model "
    "through STRAP's own documented text inputs - no STBatch, no binary files: the "
    "geometry is written to GEOINnnn.DAT (first line REPLACE or ADD; STRAP rebuilds the "
    "geometry from it when the user opens Geometry, manual 12.1.8) and the loads to "
    "STATnnn.DAT (first line ASCII, manual 12.1.6.2). Originals are kept as *.mcp-orig; "
    "out-of-date result files are moved to *.mcp-old. Refuses if the model is open in "
    "STRAP (LOCKnnn.DAT). Give files (in model_dir) or text. Then in STRAP: open "
    "Geometry once, Loads once, Solve. Use this to fix a copy of an existing model."
))
def strap_apply_to_model(model_dir: str, model: int = 1, geometry_file: str | None = None,
                         loads_file: str | None = None, geometry_text: str | None = None,
                         loads_text: str | None = None) -> dict:
    cfg = _cfg()
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to change a model."}
    folder = _resolve_dir(model_dir)
    try:
        if geometry_file:
            geometry_text = licence.guard_path(folder / geometry_file).read_text(errors="replace")
        if loads_file:
            loads_text = licence.guard_path(folder / loads_file).read_text(errors="replace")
    except (OSError, licence.ProtectedFileError) as exc:
        return {"ok": False, "error": str(exc)}
    if cfg.dry_run:
        return {"ok": True, "dry_run": True, "note": "dry_run enabled; the model was NOT changed.",
                "would_write": [n for n, t in ((f"GEOIN{model:03d}.DAT", geometry_text),
                                               (f"STAT{model:03d}.DAT", loads_text)) if t]}
    running = bool(running_strap_programs(cfg.strap_dir)) if cfg.strap_dir else None
    return apply_to_model(folder, model, geometry_text, loads_text, strap_running=running)


@server.tool(description=(
    "Solve an existing (built) model the way the STRAP GUI does: SOLVE1 MODELnnn in the "
    "model folder. Build the model first with strap_run (MODEL NEW + GEOM + LOADS), or "
    "use strap_run with SOLVE, which does both. Large models may open a "
    "'Stiffness matrix' window in which the user must press Solve. STRAP must be closed. "
    "Returns status as strap_run. solver='SOLVSCR.EXE' runs the older experiment; args "
    "overrides the arguments ({model} and {hwnd} placeholders). Background job."
))
def strap_solve_hosted(model: int = 1, model_dir: str | None = None, wait_s: float = 45,
                       clear_solver_backup: bool = False, solver: str = "SOLVE1.EXE",
                       args: str | None = None) -> dict:
    cfg = _cfg()
    directory = _resolve_dir(model_dir)
    refusal = _executor_gate(cfg)
    if refusal:
        return refusal
    if cfg.dry_run:
        return {"ok": False, "dry_run": True, "note": "dry_run enabled; the solver was NOT started."}
    solver_name = solver
    solver = find_solver(cfg.stbatch_exe.parent, solver_name)
    if solver is None:
        return {"ok": False, "error": f"{solver_name} not found next to {cfg.stbatch_exe}"}
    argv = args.split() if args else None
    busy = jobs.active()
    if busy:
        return {"ok": False, "status": "busy", "job_id": busy.id,
                "error": f"job {busy.id} is still running; check it with strap_job_status"}
    problems, actions = solve_checks(str(model), True, directory, cfg.strap_dir,
                                     clear_solver_backup)
    if problems:
        return {"ok": False, "status": "refused", "problems": problems, "actions": actions}

    def work() -> dict:
        result = solve_hosted(model, directory, solver, timeout_s=cfg.timeout_s,
                              idle_s=cfg.idle_s, end_processes=cfg.end_processes,
                              capture=cfg.capture, args=argv,
                              **({"idle_quick_s": cfg.idle_s} if actions else {}))
        out = result.summary()
        out.update(model_dir=str(directory), command_line=result.command_line,
                   host_messages=result.host_messages, actions=actions)
        return out

    return jobs.launch("strap_solve_hosted", work, wait_s)


@server.tool(description=(
    "Find out how this STRAP install solves in batch: tries, one after another on a "
    "built model, (1) SOLVE1 as the STRAP GUI does, (2) STBatch detached, "
    "(3) STBatch in a console of its own (the STBatch "
    "help says it runs from the command line), (4) the same from the STRAP program "
    "folder with MODEL n DIR, (5) the hosted SOLVSCR; stops at the first that writes "
    "RESLTnnn.DAT. solved_by is set only when those results are usable (solution_check "
    "in each attempt: zero-stiffness warnings, not-a-number values). "
    "Renames an interrupted-solution backup between attempts. Returns "
    "every attempt (status, where it stopped, windows, process parents, solver "
    "messages) and advice. Background job; STRAP must be closed."
))
def strap_solve_diagnose(model: int = 1, model_dir: str | None = None,
                         wait_s: float = 45) -> dict:
    cfg = _cfg()
    directory = _resolve_dir(model_dir)
    refusal = _executor_gate(cfg)
    if refusal:
        return refusal
    if cfg.dry_run:
        return {"ok": False, "dry_run": True, "note": "dry_run enabled; nothing was started."}
    busy = jobs.active()
    if busy:
        return {"ok": False, "status": "busy", "job_id": busy.id,
                "error": f"job {busy.id} is still running; check it with strap_job_status"}
    solver = find_solver(cfg.stbatch_exe.parent, "solvscr.exe")
    solve1 = find_solver(cfg.stbatch_exe.parent)

    def work() -> dict:
        out = diagnose_solve(model, directory, cfg.stbatch_exe, cfg.strap_dir, solver, solve1,
                             idle_s=cfg.idle_s, end_processes=cfg.end_processes,
                             capture=cfg.capture)
        out["ok"] = out["solved_by"] is not None
        out["status"] = "completed" if out["ok"] else "not_solved"
        return out

    return jobs.launch("strap_solve_diagnose", work, wait_s)


@server.tool(description=(
    "Read-only: watch the STRAP program folder's processes while the USER solves in the "
    "STRAP GUI (models list > Solve), and report every new process with its command "
    "line, working folder and parent (psutil only; nothing is started, clicked or "
    "typed). Start it, then solve in STRAP within duration_s. Stops 5 s after the last "
    "new process ended. Use the result to see which program drives the solution and "
    "with which arguments (e.g. SOLVE1.EXE), then try strap_solve_hosted with that "
    "solver. Background job."
))
def strap_watch_solve(duration_s: float = 120, wait_s: float = 2) -> dict:
    cfg = _cfg()
    if cfg.strap_dir is None:
        return {"ok": False, "error": "STRAP folder not found"}
    busy = jobs.active()
    if busy:
        return {"ok": False, "status": "busy", "job_id": busy.id,
                "error": f"job {busy.id} is still running; check it with strap_job_status"}
    strap_dir = cfg.strap_dir

    def work() -> dict:
        return watch_solver(strap_dir, duration_s=duration_s)

    return jobs.launch("strap_watch_solve", work, wait_s)


@server.tool(description=(
    "End-to-end: render geometry + loads + run file + report, run STBatch (solve, "
    "then the report once the solution has finished), and return parsed report "
    "sections. Same item fields as strap_render_geometry / strap_render_loads; "
    "set model_type='GRID' for slabs and grids. Errors name the bad field."
))
@_friendly
def strap_solve_and_report(
    mode: str = "REPLACE",
    title: str | None = None,
    joints: JsonList = None,
    members: JsonList = None,
    restraints: JsonList = None,
    materials: JsonList = None,
    cases_json: JsonList = None,
    elements: JsonList = None,
    model_dir: str | None = None,
    wait_s: float = 45,
    coord2d: bool = False,
    model_type: str | None = None,
    properties: JsonList = None,
    property_groups: JsonList = None,
) -> dict:
    directory = _resolve_dir(model_dir)
    cfg = _cfg()

    geom = strap_render_geometry(
        mode=mode, coord2d=coord2d, model_type=model_type, joints=joints, members=members,
        elements=elements, restraints=restraints, materials=materials, properties=properties,
        property_groups=property_groups, model_dir=str(directory),
    )
    if "path" not in geom:
        return {"ok": False, "stage": "geometry", "error": geom.get("error", str(geom))}
    loads = strap_render_loads(cases_json=cases_json, model_dir=str(directory))
    if "path" not in loads:
        return {"ok": False, "stage": "loads", "error": loads.get("error", str(loads))}
    report = strap_render_report(selection="full", model_dir=str(directory))

    run = RunFile(
        model="NEW" if title else "CURRENT",
        title=title,
        geom=Path(geom["path"]).name,
        loads=Path(loads["path"]).name,
        solve=True,
        reports=[ReportSpec(report_file=Path(report["path"]).name, output_file="out.csv")],
    )
    run_text = run.render()

    if cfg.read_only:
        return {"ok": False, "error": "read_only mode enabled; nothing executed.",
                "run_file": run_text}

    prepared = _prepare_run(run_text, str(directory))
    if "run_path" not in prepared:
        return {**prepared, "geometry": geom.get("path"), "loads": loads.get("path"),
                "report": report.get("path")}

    def work() -> dict:
        outcome = _run_now(prepared["run_path"], directory)
        outcome["geometry"] = geom["path"]
        outcome["loads"] = loads["path"]
        outcome["report"] = report["path"]
        parsed = _try_parse_output(directory / "out.csv")
        if parsed is not None:
            outcome["parsed_sections"] = [s.heading for s in parsed.sections]
        return outcome

    return jobs.launch("strap_solve_and_report", work, wait_s)


@server.tool(description=(
    "Report on BeamD 15 headless support. BeamD has no documented CLI/API or "
    "ASCII input format; beams arrive as Bnnn.BMD + BMPROJ.ATR (binary). Returns "
    "what is known and the honest gaps."
))
def beamd_status() -> dict:
    cfg = _cfg()
    return {
        "beamd_dir": str(cfg.beamd_dir) if cfg.beamd_dir else None,
        "documented_input_route": False,
        "documented_cli": False,
        "summary": (
            "BeamD 15 has no documented command-line, ASCII input or API. Beams are "
            "transferred from STRAP/AutoSTRAP as Bnnn.BMD plus BMPROJ.ATR (binary, "
            "undocumented). Design runs therefore cannot be driven headlessly today; "
            "outputs that ARE file-based include DXF drawings and bar schedules."
        ),
        "what_this_mcp_can_do": [
            "read/edit BeamD's design defaults in beamd.ini (atir_ini_read/atir_ini_set)",
            "read/edit bar-schedule settings in barsw.ini",
            "prepare BEAMD input data from a drawing: autostrap_convert returns 'beamd' "
            "(continuous beams where spans meet at < 30 deg, span lengths, sections, end "
            "supports by the AutoSTRAP 2019 rules: beam/column -> pinned, wall long side "
            "parallel -> fixed, wall short side parallel -> pinned) and writes "
            "beamd_lines.json",
        ],
        "transfer_rules_from_manual": [
            "for transfer to BEAMD all slab loads must be beam loads",
            "BEAMD needs a solved STRAP model for reactions and design forces",
        ],
    }


@server.tool(description=(
    "Inspect an AutoSTRAP DXF drawing (ASCII DXF). Returns the layers, the "
    "entity-type counts per layer, and sample text labels. AutoSTRAP identifies "
    "beams/columns/walls/contours by layer, so this shows how the drawing is "
    "organised before the interactive import."
))
def autostrap_inspect_dxf(dxf_path: str) -> dict:
    try:
        path = licence.guard_path(dxf_path)
    except licence.ProtectedFileError as exc:
        return {"error": str(exc)}
    if not path.exists():
        return {"error": f"file not found: {path}", "path": str(path)}
    return parse_dxf(path).as_dict()


@server.tool(description=(
    "Audit an AutoSTRAP DXF against the documented import rules (one element "
    "type per layer; beams/walls as parallel lines; columns as closed shapes; "
    "beam heights from text like '20/70'). Returns pass/warn/fail findings so "
    "the DXF is clean before the interactive AutoSTRAP conversion."
))
def autostrap_check_dxf(dxf_path: str) -> dict:
    try:
        path = licence.guard_path(dxf_path)
    except licence.ProtectedFileError as exc:
        return {"error": str(exc)}
    if not path.exists():
        return {"error": f"file not found: {path}", "path": str(path)}
    summary = parse_dxf(path)
    findings = audit_dxf(summary)
    levels = {f.level for f in findings}
    status = "fail" if "fail" in levels else "warn" if "warn" in levels else "pass"
    return {
        "path": str(path),
        "status": status,
        "findings": [f.as_dict() for f in findings],
        "layers": summary.used_layers,
        "entity_count": summary.entity_count,
    }


@server.tool(description=(
    "Report on AutoSTRAP support. AutoSTRAP's own DXF->STRAP conversion is "
    "interactive; this MCP reimplements its documented rules headlessly "
    "(autostrap_read_drawing + autostrap_convert) and can audit drawings first "
    "(autostrap_check_dxf)."
))
def autostrap_status() -> dict:
    cfg = _cfg()
    return {
        "autostrap_dir": str(cfg.strap_dir) if cfg.strap_dir else None,
        "documented_cli": False,
        "headless_conversion": "autostrap_convert (MCP reimplementation of the documented rules)",
        "file_based_support": ["read DXF/DWG", "suggest layer roles", "audit DXF readiness",
                               "convert to STRAP geometry + loads"],
        "not_generated": ["slab elements in contour spaces", "wall openings",
                          "L/T beam flanges", "rigid offsets for eccentric members"],
        "summary": (
            "AutoSTRAP's conversion is interactive: the user assigns layer roles and "
            "corrects detected elements. autostrap_convert applies the same documented "
            "rules (parallel line pairs -> beams/walls, closed shapes -> columns, "
            "'20/70' texts -> beam depth, plane or multi-level space models) and writes "
            "a STRAP batch geometry file to run with strap_run. Review its report: "
            "drawings that mix content on one layer give unreliable results."
        ),
    }


@server.tool(description=(
    "Read an ATIR settings file (program: strap|beamd|colw|found|barsw|cros, or an "
    "explicit ini_path). No section: list sections (optionally filtered by "
    "'contains'). With section: its key=value pairs. With section+key: one value. "
    "Disabled (xx-prefixed) and protection/licence entries are never returned. "
    "INI values are installation defaults; values changed in a program's Setup "
    "dialog are stored per user and take priority."
))
def atir_ini_read(program: str = "strap", section: str | None = None,
                  key: str | None = None, contains: str | None = None,
                  ini_path: str | None = None) -> dict:
    try:
        path = _ini_path(program, ini_path)
        ini = read_ini(path)
        if ini_path:
            by_name = {v.lower(): k for k, v in PROGRAM_FILES.items()}
            program = by_name.get(path.name.lower(), "")
        docs = DOCUMENTED.get(program.lower(), {})
        out: dict = {"path": str(path), "note": PRECEDENCE_NOTE}
        if section is None:
            secs = ini.sections()
            if contains:
                secs = [x for x in secs if contains.lower() in x["name"].lower()]
            out.update(sections=secs, duplicate_sections=ini.duplicate_sections(),
                       disabled_entries=ini.disabled_count(),
                       documented_sections=sorted(docs))
        elif key is None:
            out.update(section=section, values=ini.section(section),
                       documented={k: v for k, v in docs.get(section.upper(), {}).items()})
        else:
            doc = docs.get(section.upper(), {}).get(key)
            out.update(section=section, key=key, value=ini.get(section, key),
                       **({"documented": doc} if doc else {}))
        return out
    except (SensitiveEntryError, licence.ProtectedFileError) as exc:
        return {"error": str(exc)}
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}


@server.tool(description=(
    "Set one value in an ATIR settings file (program: strap|beamd|colw|found|barsw|"
    "cros, or ini_path). Surgical edit: only that line changes; a one-time backup "
    "<file>.mcp-orig is kept. Honours read_only and dry_run (dry_run previews). "
    "[UTILITIES] entries are commands STRAP executes, so they need "
    "confirm_command=True after the user approves. Protection/licence entries "
    "cannot be written. Restart the ATIR program for changes to apply."
))
def atir_ini_set(program: str, section: str, key: str, value: str,
                 ini_path: str | None = None, confirm_command: bool = False) -> dict:
    cfg = _cfg()
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to edit settings."}
    if section.upper() in COMMAND_SECTIONS and not confirm_command:
        return {"ok": False, "confirmation_required": True,
                "error": (f"[{section}] holds commands that STRAP runs from its menu. "
                          "Show the user the exact command and call again with "
                          "confirm_command=True once they approve.")}
    try:
        path = _ini_path(program, ini_path)
        ini = read_ini(path)
        old, new_line = ini.set(section, key, value)
        result = {"ok": True, "path": str(path), "section": section, "key": key,
                  "old": old, "new": value, "line": new_line, "note": PRECEDENCE_NOTE}
        if cfg.dry_run:
            result.update(dry_run=True, written=False)
            return result
        result.update(written=True, backup=str(write_ini(path, ini)))
        return result
    except (SensitiveEntryError, licence.ProtectedFileError) as exc:
        return {"ok": False, "error": str(exc)}
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def _install_file(name: str, path: str | None) -> Path:
    if path:
        return licence.guard_path(path)
    cfg = _cfg()
    if not cfg.strap_dir:
        raise FileNotFoundError("ATIR install folder not found; set STRAP_HOME or pass a path")
    return licence.guard_path(cfg.strap_dir / name)


@server.tool(description=(
    "List CroSec's parametric section shapes (from crosec.atr): name, the "
    "dimension labels each shape needs, and its built-in validity messages."
))
def cros_list_shapes(catalog_path: str | None = None) -> dict:
    try:
        cat = read_catalog(_install_file("crosec.atr", catalog_path))
    except (OSError, licence.ProtectedFileError) as exc:
        return {"error": str(exc)}
    return {"count": len(cat), "shapes": [sh.info() for sh in cat.values()]}


@server.tool(description=(
    "Compute section properties for a CroSec shape without running CroSec: "
    "evaluates crosec.atr with the given dimensions (JSON object keyed by the "
    "shape's dimension labels, e.g. {\"B\":200,\"H\":300,\"T1\":10,\"T2\":10}), "
    "runs CroSec's own checks plus geometry checks, and returns area, centroid, "
    "Ix/Iy/Ixy, principal moments and elastic moduli (units follow the inputs). "
    "J is not computed. With strap_property_no, also returns STRAP property "
    "lines: 'UNITS <units>' (the dimensions' unit, default MM) + the property line "
    "(drawing y = beam local x2, so I3 = Ix and I2 = Iy)."
))
def cros_section_properties(shape: str, dims_json: str,
                            strap_property_no: int | None = None,
                            catalog_path: str | None = None,
                            include_contours: bool = False,
                            units: str = "MM") -> dict:
    try:
        cat = read_catalog(_install_file("crosec.atr", catalog_path))
        result = evaluate_shape(find_shape(cat, shape), json.loads(dims_json))
    except (OSError, licence.ProtectedFileError, KeyError, ValueError) as exc:
        return {"error": str(exc)}
    if not include_contours:
        result.pop("contours", None)
    props = result.get("properties")
    if props and strap_property_no is not None:
        line = (f"{strap_property_no}  A  {props['area']:.6g}  I2  {props['Iy']:.6g}  "
                f"I3  {props['Ix']:.6g}")
        result["strap_property_lines"] = [f"UNITS {units.upper()}", line]
        result["strap_property_line"] = line
        result["strap_property_note"] = (
            f"Values are in the units of the dimensions ({units.upper()}): put both lines "
            "under / PROPERTY DEFINITION - the UNITS line sets the length unit for the "
            "property (as STRAP writes 'UNITS CM'); without it the numbers are read in "
            "the model units. A/I2/I3 is the space-frame form; for a plane grid STRAP "
            "documents 'A .. INERT .. J ..'. Assumes the section height (drawing y) is the "
            "beam's local x2 axis. J is omitted.")
    return result


@server.tool(description=(
    "Describe the 36 data items of a STRAP steel-table section for a shape code "
    "(1=I 2=U 3=RHS 4=L 5=T 6=Pipe 7=2L 8=2[ 9=I+[ 30=user cold-formed). Units: "
    "cm or inch; item 1 is weight per metre x 10."
))
def steel_table_items(code: int = 1) -> dict:
    if code not in SHAPE_CODES:
        return {"error": f"unknown shape code {code}", "codes": SHAPE_CODES}
    return {"code": code, "shape": SHAPE_CODES[code],
            "items": {i + 1: name for i, name in enumerate(item_names(code))}}


@server.tool(description=(
    "Write a STRAP steel-table ASCII file (the documented exchange format) that "
    "STRAP's steel-table utility imports via Retrieve sections > ASCII file. "
    "types_json: [{name (max 8 chars), code, sections: [{title (max 16), items: "
    "[36 numbers]}]}]. Writes model_dir/<file_name> and returns the text."
))
def steel_table_write(types_json: str, file_name: str = "user_sections.txt",
                      model_dir: str | None = None) -> dict:
    try:
        types = [SteelType(name=t["name"], code=int(t["code"]),
                           sections=[SteelSection(title=x["title"],
                                                  items=[float(v) for v in x["items"]])
                                     for x in t.get("sections", [])])
                 for t in json.loads(types_json)]
        text = render_ascii(types)
        path = licence.guard_path(_workspace(_resolve_dir(model_dir)) / file_name)
    except (KeyError, ValueError, TypeError, licence.ProtectedFileError) as exc:
        return {"error": str(exc)}
    if _cfg().read_only:
        return {"ok": False, "error": "read_only mode is enabled", "text": text}
    path.write_bytes(text.encode("latin-1"))
    return {"ok": True, "path": str(path), "text": text,
            "next_step": "In STRAP: Utilities > steel sections table > Retrieve sections > ASCII file."}


@server.tool(description=(
    "Read a STRAP steel-table ASCII file and return each section's 36 items by name."
))
def steel_table_read(path: str) -> dict:
    try:
        types = parse_ascii(licence.guard_path(path).read_bytes().decode("latin-1"))
    except (OSError, ValueError, licence.ProtectedFileError) as exc:
        return {"error": str(exc)}
    return {"types": [{"name": t.name, "code": t.code, "shape": SHAPE_CODES.get(t.code),
                       "sections": [{"title": x.title, "items": x.named(t.code)}
                                    for x in t.sections]} for t in types]}


@server.tool(description=(
    "List the user cold-formed shapes defined in USERSECT.DAT (segment chains) with "
    "their parameter prompts. With shape + params_json (list of numbers) also "
    "returns the signed segment lengths (+ right/up, - left/down)."
))
def coldformed_list_shapes(shape: str | None = None, params_json: str | None = None,
                           usersect_path: str | None = None) -> dict:
    try:
        f = read_usersect(_install_file("usersect.dat", usersect_path))
    except (OSError, ValueError, licence.ProtectedFileError) as exc:
        return {"error": str(exc)}
    out = {"count": len(f.shapes),
           "shapes": [{"line": i + 1, **sh.info()} for i, sh in enumerate(f.shapes)]}
    if shape:
        match = [sh for sh in f.shapes if sh.title.strip().lower() == shape.strip().lower()]
        if not match:
            return {"error": f"unknown shape {shape!r}"}
        out["selected"] = match[0].info()
        if params_json:
            try:
                out["segment_lengths"] = match[0].segment_lengths(
                    [float(v) for v in json.loads(params_json)])
            except ValueError as exc:
                out["error"] = str(exc)
    return out


@server.tool(description=(
    "Add a new cold-formed shape to USERSECT.DAT (documented as user-editable). "
    "shape_json: {title, nseg, npar, double (0/1), xdis, first_horizontal (0/1), "
    "xht, ityp, param_from_segments [npar rows of per-segment factors], prompts "
    "[npar], segments_from_params [nseg rows of per-parameter factors]}. Max 14 "
    "segments / 7 parameters. One-time backup <file>.mcp-orig; honours read_only "
    "and dry_run."
))
def coldformed_add_shape(shape_json: str, usersect_path: str | None = None) -> dict:
    cfg = _cfg()
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled"}
    try:
        shape = ColdFormedShape(**json.loads(shape_json))
        path = _install_file("usersect.dat", usersect_path)
        f = read_usersect(path)
        line_no = f.add(shape)
    except (OSError, ValueError, TypeError, licence.ProtectedFileError) as exc:
        return {"ok": False, "error": str(exc)}
    result = {"ok": True, "path": str(path), "title_line": line_no,
              "steel_table_item_30": 100 * line_no, "block": shape.render()}
    if cfg.dry_run:
        result.update(dry_run=True, written=False)
        return result
    backup = path.with_name(path.name + ".mcp-orig")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
    path.write_bytes(f.render().encode("latin-1"))
    result.update(written=True, backup=str(backup))
    return result


@server.tool(description=(
    "Read a DXF (or DWG, if the ODA File Converter is installed) for conversion: "
    "units, extent, per-layer counts of lines / closed shapes / circles / texts, "
    "and a suggested role per layer (beam|wall|column|contour|ignore) guessed from "
    "layer names. Show the suggestion to the user and confirm roles before converting."
))
def autostrap_read_drawing(path: str) -> dict:
    try:
        dwg = read_drawing(licence.guard_path(path))
    except (OSError, RuntimeError, licence.ProtectedFileError) as exc:
        return {"error": str(exc)}
    summary = dwg.summary()
    unit_warnings: list[str] = []
    _scale_factor(dwg, None, unit_warnings)          # same plausibility check as convert
    summary["warnings"] = list(summary.get("warnings", [])) + unit_warnings
    summary["extent_note"] = "extent is in drawing units; metres = extent x metres_per_unit"
    return {**summary, "suggested_roles": suggest_roles(dwg.layers)}


@server.tool(description=(
    "Convert a layered DXF/DWG plan into a STRAP model headlessly, applying "
    "AutoSTRAP's documented rules: parallel line pairs on beam/wall layers become "
    "members along the centre line (width = spacing), closed shapes on column layers "
    "become columns, texts like '20/70' on a beam set its depth. roles_json maps "
    "layer -> beam|wall|column|contour|ignore. model='plane' (one level, written as "
    "STRAP MODEL GRID; supports at columns and where beams/slab meet walls; default "
    "pinned) or 'space' (levels_json elevations in m above base; columns/walls between "
    "levels, fixed base). units overrides the drawing units (mm|cm|m|in|ft); "
    "drawing_scale=N for sheets drawn at 1:N. slab_thickness (m) meshes every 'space' "
    "(area enclosed by beams, walls, contours; openings = areas enclosed by contour "
    "lines inside a slab) with slab_element_size elements; slab_dead/slab_live are "
    "loads (kN/m2): slab_load_to='elements' (pressure on the slab elements), "
    "'beams' (two-way: STRAP's own global area loads with BEAM, STRAP distributes them "
    "to the surrounding beams - needed for BEAMD; works without slab elements) or "
    "'beams_x'/'beams_y' (one-way strips, 50% to each end beam; non-rectangular spaces "
    "fall back to two-way). self_weight adds 'SELF X3 -1' for beams, columns and "
    "elements to DEAD (density from the STRAP material). "
    "point_loads_json: [{x, y, dead?, live?}] kN - on a beam as a point beam load, "
    "else at a model node. flanged_beams: a 3rd/4th parallel line beside a beam makes "
    "it an L/T section (flange_thickness, default slab_thickness; plane models). "
    "dead_load/live_load: uniform kN/m on all beams. force_unit 'KN' or 'TON' (model "
    "units; all loads are given in it, lengths in m). Wall openings come from the two "
    "lines across a wall plus text on the wall layer ('80/240' height 240, '+105' sill, "
    "default 100, text units). column_offsets (space models) writes OFFS so off-centre "
    "columns keep their true axis. beam_piece_length splits beams so results exist "
    "along spans. floor_drawings_json (space models): one drawing per floor, "
    "[{z, path}] - each level's beams and slabs come from its drawing, the columns and "
    "walls under a level from that level's drawing; levels not listed use 'path'. The "
    "report includes 'beamd': continuous beams, spans and end supports by the "
    "AutoSTRAP->BEAMD rules. Writes geom_in.dat (+ loads_in.dat, beamd_lines.json) "
    "to model_dir; run with strap_render_run_file + strap_run, or apply to an existing "
    "model with strap_apply_to_model."
))
def autostrap_convert(path: str, roles_json: str, model: str = "plane",
                      levels_json: str = "[3.0]", base: float = 0.0,
                      units: str | None = None, drawing_scale: float = 1.0,
                      beam_min_width: float = 0.10, beam_max_width: float = 1.50,
                      wall_min_width: float = 0.10, wall_max_width: float = 0.60,
                      beam_depth: float = 0.50, text_units: str = "cm",
                      support: str | None = None, wall_node_spacing: float = 1.0,
                      wall_element_size: float = 1.0, material: str = "CONC",
                      dead_load: float | None = None, live_load: float | None = None,
                      slab_thickness: float | None = None, slab_element_size: float = 1.0,
                      slab_min_size: float = 0.10, slab_mesh_angle: float = 0.0,
                      slab_dead: float | None = None, slab_live: float | None = None,
                      slab_load_to: str = "elements", point_loads_json: str = "[]",
                      flanged_beams: bool = False, flange_max: float = 1.5,
                      flange_thickness: float | None = None, force_unit: str = "KN",
                      column_offsets: bool = False, beam_piece_length: float | None = None,
                      self_weight: bool = False, floor_drawings_json: str | None = None,
                      model_dir: str | None = None, preview_lines: int = 40) -> dict:
    try:
        opts = ConvertOptions(
            roles=json.loads(roles_json), units=units, drawing_scale=drawing_scale,
            model=model, levels=[float(z) for z in json.loads(levels_json)], base=base,
            beam_width=(beam_min_width, beam_max_width),
            wall_width=(wall_min_width, wall_max_width), beam_depth=beam_depth,
            text_units=text_units, support=support, wall_node_spacing=wall_node_spacing,
            wall_element_size=wall_element_size, material=material,
            dead_load=dead_load, live_load=live_load, slab_thickness=slab_thickness,
            slab_element_size=slab_element_size, slab_min_size=slab_min_size,
            slab_mesh_angle=slab_mesh_angle, slab_dead=slab_dead, slab_live=slab_live,
            slab_load_to=slab_load_to, point_loads=json.loads(point_loads_json or "[]"),
            flanged_beams=flanged_beams, flange_max=flange_max,
            flange_thickness=flange_thickness, force_unit=force_unit,
            column_offsets=column_offsets, beam_piece_length=beam_piece_length,
            self_weight=self_weight)
        floors = json.loads(floor_drawings_json) if floor_drawings_json else []
        if floors:
            if model != "space":
                raise ValueError("floor_drawings_json needs model='space'")
            by_z = {float(f["z"]): str(f["path"]) for f in floors}
            unknown = sorted(set(by_z) - set(opts.levels))
            if unknown:
                raise ValueError(f"floor_drawings_json levels {unknown} are not in levels_json")
            opts.validate()
            plans: dict = {}
            for z in opts.levels:
                src = by_z.get(z, path)
                if src not in plans:
                    plans[src] = analyse(read_drawing(licence.guard_path(src)), opts)
            result = build_model({z: plans[by_z.get(z, path)] for z in opts.levels}, opts)
            result.report["floor_drawings"] = {f"{z:g}": by_z.get(z, path) for z in opts.levels}
        else:
            dwg = read_drawing(licence.guard_path(path))
            result = convert_drawing(dwg, opts)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError,
            licence.ProtectedFileError) as exc:
        return {"ok": False, "error": str(exc)}
    out = {"ok": True, "report": result.report,
           "preview": result.geometry.splitlines()[:preview_lines]}
    if _cfg().read_only:
        out["note"] = "read_only mode: files not written"
        out["geometry"] = result.geometry
        return out
    directory = _workspace(_resolve_dir(model_dir))
    geom_path = directory / "geom_in.dat"
    geom_path.write_text(result.geometry, encoding="ascii", newline="\r\n")
    out["geometry_file"] = str(geom_path)
    if result.loads:
        loads_path = directory / "loads_in.dat"
        loads_path.write_text(result.loads, encoding="ascii", newline="\r\n")
        out["loads_file"] = str(loads_path)
    beamd_path = directory / "beamd_lines.json"
    beamd_path.write_text(json.dumps(result.report["beamd"], indent=1), encoding="utf-8")
    out["beamd_file"] = str(beamd_path)
    out["next_step"] = ("Review the report, then strap_render_run_file(model='NEW', "
                        "geom='geom_in.dat'" + (", loads='loads_in.dat'" if result.loads else "")
                        + ", solve=True) and strap_run.")
    return out


def _executor_gate(cfg: Config) -> dict | None:
    """Common refusal for tools that launch STBatch (read_only, missing exe)."""
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to run STBatch."}
    if not cfg.stbatch_available:
        return {"ok": False, "error": "STBatch.exe not found. Set STRAP_HOME to the install folder."}
    return None


@server.tool(description=(
    "Export a STRAP model to STAAD (.std), StruCAD neutral (.snf) or SDNF (.sdn) "
    "headlessly through STBatch, using ATIR's own report templates with a fixed "
    "output name (ATIR's shipped export jobs open a file dialog). format: "
    "staad|strucad|sdnf; model: model number or 'CURRENT'. dry_run writes the "
    "run file only."
))
def strap_export(format: str, model: str = "CURRENT", output_name: str | None = None,
                 model_dir: str | None = None, wait_s: float = 45) -> dict:
    cfg = _cfg()
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to export."}
    if format not in EXPORTS:
        return {"ok": False, "error": f"format must be one of {sorted(EXPORTS)}"}
    if not cfg.strap_dir:
        return {"ok": False, "error": "ATIR install folder not found; set STRAP_HOME"}
    directory = _workspace(_resolve_dir(model_dir))
    try:
        run, out_name = export_run_file(format, str(model), cfg.strap_dir, directory, output_name)
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    prepared = _prepare_run(run.render(), str(directory))
    if "run_path" not in prepared:
        return prepared

    def work() -> dict:
        result = _run_now(prepared["run_path"], directory)
        result["output_file"] = str(directory / out_name)
        result["output_exists"] = (directory / out_name).exists()
        return result

    return jobs.launch("strap_export", work, wait_s)


@server.tool(description=(
    "Run the live verification matrix (Track B) against the installed STBatch in a "
    "fresh sub-folder of model_dir: B1 new model + geometry + loads + solve + report, "
    "B6 edit the B1 model with an ADD file, B7 a MODEL GRID plane grid (the model "
    "type slabs need), and only with include_error_case=true "
    "B3 deliberately bad geometry (STBatch then shows a message box that needs a "
    "click). Records exit codes, created files, error files and the model number "
    "STBatch assigned, and checks that the reactions read back add up to the applied "
    "load; writes verification_report.json. ok = every solved step passed. "
    "For contributors with STRAP installed. Never uses the "
    "dialog-opening '*.ext' report form."
))
def strap_verify_install(model_dir: str | None = None, timeout_s: int = 600,
                         include_error_case: bool = False, wait_s: float = 45) -> dict:
    cfg = _cfg()
    refusal = _executor_gate(cfg)
    if refusal:
        return refusal
    if cfg.dry_run:
        return {"ok": False, "error": "dry_run is enabled; verification must execute STBatch."}
    directory = _workspace(_resolve_dir(model_dir))

    def work() -> dict:
        try:
            report = run_verification(cfg.stbatch_exe, directory, timeout_s,
                                      include_error_case, **cfg.runner_options())
            return {"ok": report["all_ok"], **report}
        except OSError as exc:
            return {"ok": False, "error": str(exc)}

    return jobs.launch("strap_verify_install", work, wait_s)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _report_delimiter() -> str:
    """The separator STRAP writes in delimited reports: strap.ini [MISC] Delimiter
    (an ASCII code) when readable, else the configured default."""
    cfg = _cfg()
    if cfg.strap_dir:
        try:
            ini = read_ini(licence.guard_path(cfg.strap_dir / PROGRAM_FILES["strap"]))
            return delimiter_from_ascii(ini.get("MISC", "Delimiter"), cfg.delimiter)
        except OSError:
            pass
    return cfg.delimiter


def _ini_path(program: str, ini_path: str | None) -> Path:
    if ini_path:
        return licence.guard_path(ini_path)
    name = PROGRAM_FILES.get(program.lower())
    if name is None:
        raise ValueError(f"program must be one of {sorted(PROGRAM_FILES)}")
    cfg = _cfg()
    if not cfg.strap_dir:
        raise FileNotFoundError("ATIR install folder not found; set STRAP_HOME or pass ini_path")
    return licence.guard_path(cfg.strap_dir / name)


def _try_parse_output(path: Path):
    if not path.exists():
        return None
    try:
        return parse_report(path.read_text(errors="replace"), delimiter=_report_delimiter())
    except OSError:
        return None


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()

"""The strap-mcp MCP server.

Registers tools for ATIR's products (STRAP, AutoSTRAP, CroSec, steel tables,
BeamD/ColW/Found settings) that work through files and STBatch only. Every tool
honours the safety flags in :class:`~strap_mcp.config.Config` (``read_only`` /
``dry_run``); tools that launch ATIR programs also need a licence declaration
(:mod:`strap_mcp.licence`), which is asked for, never checked.

Run with ``strap-mcp`` (console script) or ``python -m strap_mcp``. The server
speaks MCP over stdio (default for Claude Desktop / MCP clients).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import __version__, licence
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
from .dxf2strap import convert as convert_drawing
from .dxf2strap import suggest_roles
from .dxfgeom import read_drawing
from .geoin import read_geoin
from .geometry import (
    Copy,
    GeometryFile,
    Joint,
    Material,
    Member,
    Property,
    Release,
    Restraint,
    Spring,
)
from .loads import (
    BeamLoad,
    Combination,
    JointLoad,
    LoadsFile,
    Pressure,
    SupportDisplacement,
)
from .report import ReportTemplate, full_model_template
from .results import parse_report
from .stbatch import ReportSpec, RunFile, run_stbatch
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
        "automation. Not affiliated with ATIR. Before running any ATIR program, ask "
        "the user whether they have a licence or trial and call "
        "atir_confirm_licence; never inspect licence files or the registry. "
        "Engineering results must be checked by a qualified engineer."
    ),
)

_MODEL_FILE_RE = re.compile(r"(?:GEOM|GEOIN|STAT|RESLT|FORCE|COMB)(\d{3})\.DAT", re.IGNORECASE)


def _cfg() -> Config:
    return Config.from_env()


def _resolve_dir(path: str | None) -> Path:
    return Path(path) if path else _cfg().model_dir


def _json_list(text: str, model_cls):
    data = json.loads(text) if isinstance(text, str) else text
    if not isinstance(data, list):
        raise ValueError(f"expected a JSON list of {model_cls.__name__}")
    return [model_cls(**item) for item in data]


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
    return _cfg().status()


@server.tool(description=(
    "Record the user's licence declaration for this session: mode='licensed' or "
    "'trial'. Call this ONLY after asking the user. The MCP never verifies "
    "licences (no registry, no licence files); tools that launch ATIR programs "
    "just require this declaration."
))
def atir_confirm_licence(mode: str) -> dict:
    try:
        stored = licence.declare(mode)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "licence_declared": stored,
            "note": "self-declared by the user; not verified"}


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
    "summary (headers, joint/member counts) and, with include_lines, the sections."
))
def strap_read_geoin(path: str | None = None, model: int | None = None,
                     model_dir: str | None = None, include_lines: bool = False,
                     max_lines: int = 400) -> dict:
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
        budget = max_lines
        sections = []
        for sec in geo.nonempty():
            if budget <= 0:
                out["truncated"] = True
                break
            sections.append({"header": sec.header, "canonical": sec.canonical,
                             "lines": sec.lines[:budget]})
            budget -= len(sec.lines)
        out["sections"] = sections
    return out


@server.tool(description=(
    "Render a STRAP batch geometry file (GEOINnnn.DAT / Command Mode grammar). "
    "Pass JSON arrays of typed items (joints/members/restraints/materials/"
    "properties/springs/releases/copies/rotations) and/or raw 'sections' "
    "[{header, lines}] for full command control (ranges, meshes, rigid links). "
    "Properties: kind RECT|PIPE|TAB|THICK|A, or kind='COMP' with shape "
    "RECT|L|T|I|PIPE|TUBE|CIRC|U and dims {H2,H3,T1..T5,L1..L3} (+ j, sf, sf2, "
    "sf3, rotate, mat); property_units e.g. 'CM'. copies: [{ref_node, to:[x,y,z] "
    "or to_node, elem_inc, node_inc, nodes}]. rotations: [{beta, members}]. "
    "Returns text + path."
))
def strap_render_geometry(
    mode: str = "REPLACE",
    coord2d: bool = False,
    joints: str = "[]",
    members: str = "[]",
    restraints: str = "[]",
    materials: str = "[]",
    properties: str = "[]",
    property_groups: str = "[]",
    springs: str = "[]",
    releases: str = "[]",
    copies: str = "[]",
    rotations: str = "[]",
    property_units: str | None = None,
    sections: str = "[]",
    model_dir: str | None = None,
) -> dict:
    directory = _resolve_dir(model_dir)
    geom = GeometryFile(mode=mode)

    geom.add_joints(_json_list(joints, Joint), coord2d=coord2d)
    geom.add_members(_json_list(members, Member))
    geom.add_restraints(_json_list(restraints, Restraint))
    geom.add_materials(_json_list(materials, Material))
    geom.add_properties(_json_list(properties, Property), units=property_units)
    geom.add_springs(_json_list(springs, Spring))
    geom.add_releases(_json_list(releases, Release))
    geom.add_copies(_json_list(copies, Copy))
    geom.add_member_rotations([(r["beta"], r["members"]) for r in _json_list(rotations, dict)])
    geom.add_property_groups(_json_list(property_groups, str))
    for raw in _json_list(sections, dict):
        geom.section(raw["header"], raw["lines"])

    text = geom.render()
    path = _workspace(directory) / "geom_in.dat"
    return {"text": text, "path": str(path), "written": _write_generated(path, text),
            "mode": mode, "coord2d": coord2d}


@server.tool(description=(
    "Render a STRAP batch load file (ASCII + load cases + / END STATIC). "
    "Pass a JSON array of load cases: each has 'title' plus optional "
    "beam_loads/joint_loads/displacements/pressures/combinations/global_loads. "
    "Returns text + path."
))
def strap_render_loads(cases_json: str = "[]", model_dir: str | None = None) -> dict:
    directory = _resolve_dir(model_dir)
    raw = json.loads(cases_json)
    if not isinstance(raw, list):
        raise ValueError("cases_json must be a JSON list of load cases")

    loads = LoadsFile()
    for item in raw:
        case = loads.add_case(item["title"])
        if item.get("beam_loads"):
            loads.beam_loads(case, [BeamLoad(**b) for b in item["beam_loads"]])
        if item.get("joint_loads"):
            loads.joint_loads(case, [JointLoad(**j) for j in item["joint_loads"]])
        if item.get("displacements"):
            loads.displacements(case, [SupportDisplacement(**d) for d in item["displacements"]])
        if item.get("pressures"):
            loads.pressures(case, [Pressure(**p) for p in item["pressures"]])
        for comb in item.get("combinations", []):
            loads.combination(case, Combination(**comb))
        if item.get("global_loads"):
            loads.add(case, "/ GLOBAL LOADS", item["global_loads"])

    text = loads.render()
    path = _workspace(directory) / "loads_in.dat"
    return {"text": text, "path": str(path), "written": _write_generated(path, text)}


@server.tool(description=(
    "Render a STBatch run file. model is CURRENT, NEW or a model number; "
    "solve=true instructs STBatch to solve; reports are [report_file, output_file] pairs."
))
def strap_render_run_file(
    model: str = "CURRENT",
    title: str | None = None,
    directory: str | None = None,
    geom: str | None = None,
    loads: str | None = None,
    solve: bool = False,
    reports: str = "[]",
    model_dir: str | None = None,
) -> dict:
    base = _resolve_dir(model_dir)
    rep_specs = [ReportSpec(**r) for r in json.loads(reports)]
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
    "Run STBatch on a run file (text or path). Enforces read_only/dry_run. "
    "After running, reads back produced error files (ERR*.LST) and report outputs."
))
def strap_run(run_file_text: str, model_dir: str | None = None) -> dict:
    cfg = _cfg()
    directory = _resolve_dir(model_dir)
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to run STBatch."}
    if not cfg.stbatch_available:
        return {
            "ok": False,
            "error": (
                "STBatch.exe not found. Install STRAP and set STRAP_HOME (or STRAP_PATH) "
                "to the install folder."
            ),
        }

    run_path = _workspace(directory) / "run.dat"
    run_path.write_text(run_file_text, encoding="ascii", newline="\r\n")

    if cfg.dry_run:
        return {"ok": True, "dry_run": True, "run_file": str(run_path),
                "note": "dry_run enabled; STBatch was NOT executed."}

    needs = licence.require(cfg.licence)
    if needs:
        needs["run_file"] = str(run_path)
        return needs

    result = run_stbatch(run_path, cfg.stbatch_exe, cwd=directory, timeout_s=cfg.timeout_s)
    summary = result.summary()
    # Only report *fresh* error files (written by this run), not stale ones.
    summary["errors"] = _read_fresh_errors(directory, result.fresh_errors)
    summary["model_dir"] = str(directory)
    return summary


@server.tool(description=(
    "End-to-end: render geometry + loads + run file + report, run STBatch, and "
    "return parsed report sections. The highest-level convenience tool."
))
def strap_solve_and_report(
    mode: str = "REPLACE",
    title: str | None = None,
    joints: str = "[]",
    members: str = "[]",
    restraints: str = "[]",
    materials: str = "[]",
    cases_json: str = "[]",
    model_dir: str | None = None,
) -> dict:
    directory = _resolve_dir(model_dir)
    cfg = _cfg()

    geom = strap_render_geometry(
        mode=mode, joints=joints, members=members,
        restraints=restraints, materials=materials, model_dir=str(directory),
    )
    loads = strap_render_loads(cases_json=cases_json, model_dir=str(directory))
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

    outcome = strap_run(run_file_text=run_text, model_dir=str(directory))
    outcome["geometry"] = geom["path"]
    outcome["loads"] = loads["path"]
    outcome["report"] = report["path"]
    parsed = _try_parse_output(directory / "out.csv")
    if parsed is not None:
        outcome["parsed_sections"] = [s.heading for s in parsed.sections]
    return outcome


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
    "J is not computed. With strap_property_no, also returns a STRAP property "
    "line (drawing y = beam local x2, so I3 = Ix and I2 = Iy)."
))
def cros_section_properties(shape: str, dims_json: str,
                            strap_property_no: int | None = None,
                            catalog_path: str | None = None,
                            include_contours: bool = False) -> dict:
    try:
        cat = read_catalog(_install_file("crosec.atr", catalog_path))
        result = evaluate_shape(find_shape(cat, shape), json.loads(dims_json))
    except (OSError, licence.ProtectedFileError, KeyError, ValueError) as exc:
        return {"error": str(exc)}
    if not include_contours:
        result.pop("contours", None)
    props = result.get("properties")
    if props and strap_property_no is not None:
        result["strap_property_line"] = (
            f"{strap_property_no}  A  {props['area']:.6g}  I2  {props['Iy']:.6g}  "
            f"I3  {props['Ix']:.6g}")
        result["strap_property_note"] = (
            "Use under / PROPERTY DEFINITION (raw property). Assumes the section "
            "height (drawing y) is the beam's local x2 axis. J is omitted.")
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
    return {**dwg.summary(), "suggested_roles": suggest_roles(dwg.layers)}


@server.tool(description=(
    "Convert a layered DXF/DWG plan into a STRAP model headlessly, applying "
    "AutoSTRAP's documented rules: parallel line pairs on beam/wall layers become "
    "members along the centre line (width = spacing), closed shapes on column layers "
    "become columns, texts like '20/70' on a beam set its depth. roles_json maps "
    "layer -> beam|wall|column|contour|ignore. model='plane' (one level, supports at "
    "columns and along walls) or 'space' (levels_json elevations in m above base; "
    "columns/walls between levels, fixed base). units overrides the drawing units "
    "(mm|cm|m|in|ft); drawing_scale=N for sheets drawn at 1:N. Optional uniform "
    "dead/live loads (kN/m) on all beams. Writes geom_in.dat (+ loads_in.dat) to "
    "model_dir and returns a report; run with strap_render_run_file + strap_run."
))
def autostrap_convert(path: str, roles_json: str, model: str = "plane",
                      levels_json: str = "[3.0]", base: float = 0.0,
                      units: str | None = None, drawing_scale: float = 1.0,
                      beam_min_width: float = 0.10, beam_max_width: float = 1.50,
                      wall_min_width: float = 0.10, wall_max_width: float = 0.60,
                      beam_depth: float = 0.50, text_units: str = "cm",
                      support: str = "fixed", wall_node_spacing: float = 1.0,
                      wall_element_size: float = 1.0, material: str = "CONC",
                      dead_load: float | None = None, live_load: float | None = None,
                      model_dir: str | None = None, preview_lines: int = 40) -> dict:
    try:
        opts = ConvertOptions(
            roles=json.loads(roles_json), units=units, drawing_scale=drawing_scale,
            model=model, levels=[float(z) for z in json.loads(levels_json)], base=base,
            beam_width=(beam_min_width, beam_max_width),
            wall_width=(wall_min_width, wall_max_width), beam_depth=beam_depth,
            text_units=text_units, support=support, wall_node_spacing=wall_node_spacing,
            wall_element_size=wall_element_size, material=material,
            dead_load=dead_load, live_load=live_load)
        dwg = read_drawing(licence.guard_path(path))
        result = convert_drawing(dwg, opts)
    except (OSError, RuntimeError, ValueError, TypeError, licence.ProtectedFileError) as exc:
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
    out["next_step"] = ("Review the report, then strap_render_run_file(model='NEW', "
                        "geom='geom_in.dat'" + (", loads='loads_in.dat'" if result.loads else "")
                        + ", solve=True) and strap_run (needs a licence declaration).")
    return out


def _executor_gate(cfg: Config) -> dict | None:
    """Common refusal for tools that launch STBatch (read_only, missing exe, licence)."""
    if cfg.read_only:
        return {"ok": False, "error": "read_only mode is enabled; refusing to run STBatch."}
    if not cfg.stbatch_available:
        return {"ok": False, "error": "STBatch.exe not found. Set STRAP_HOME to the install folder."}
    return licence.require(cfg.licence)


@server.tool(description=(
    "Export a STRAP model to STAAD (.std), StruCAD neutral (.snf) or SDNF (.sdn) "
    "headlessly through STBatch, using ATIR's own report templates with a fixed "
    "output name (ATIR's shipped export jobs open a file dialog). format: "
    "staad|strucad|sdnf; model: model number or 'CURRENT'. Requires a licence "
    "declaration (ask the user, then atir_confirm_licence). dry_run writes the run "
    "file only."
))
def strap_export(format: str, model: str = "CURRENT", output_name: str | None = None,
                 model_dir: str | None = None) -> dict:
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
    result = strap_run(run_file_text=run.render(), model_dir=str(directory))
    result["output_file"] = str(directory / out_name)
    result["output_exists"] = (directory / out_name).exists()
    return result


@server.tool(description=(
    "Run the live verification matrix (Track B) against the installed STBatch in a "
    "fresh sub-folder of model_dir: B1 new model + geometry + loads + solve + report, "
    "B3 deliberately bad geometry (error file naming), B6 edit the B1 model with an "
    "ADD file. Records exit codes, created files, error files and the model number "
    "STBatch assigned; writes verification_report.json. For contributors with a "
    "licensed or trial STRAP: requires a licence declaration. Never uses the "
    "dialog-opening '*.ext' report form."
))
def strap_verify_install(model_dir: str | None = None, timeout_s: int = 600) -> dict:
    cfg = _cfg()
    refusal = _executor_gate(cfg)
    if refusal:
        return refusal
    if cfg.dry_run:
        return {"ok": False, "error": "dry_run is enabled; verification must execute STBatch."}
    directory = _workspace(_resolve_dir(model_dir))
    try:
        return {"ok": True, **run_verification(cfg.stbatch_exe, directory, timeout_s)}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _read_fresh_errors(directory: Path, names: list[str]) -> list[dict[str, str]]:
    """Read the contents of the error files *this run* wrote (not stale ones)."""
    out = []
    for name in names:
        try:
            out.append({"file": name, "text": (directory / name).read_text(errors="replace")[-2000:]})
        except OSError:
            out.append({"file": name, "text": ""})
    return out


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

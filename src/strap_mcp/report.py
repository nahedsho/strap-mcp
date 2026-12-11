"""Builder for STBatch *report* files and the documented parameter catalog.

A report file tells STBatch what to write to the output file and in what format.
Structure (from ``stbatch.chm``):

    [SECTIONS]         optional per-section-type formats (``#TYPE ... #END TYPE``)
    [REPORT]           the report body: text, ``#IF`` / ``#LOOP`` / ``#SET`` / ``#DEFINE``
    [END]

Every ``#``-prefixed token is a *command* or *parameter*. The catalogs below are
extracted from ``stbatch.chm`` and are the documented surface for reading a model
back out (nodes, beams, results, reactions, ...) in a machine-friendly, delimited
form.
"""

from __future__ import annotations

from pathlib import Path

# --- #IF conditions (documented) ----------------------------------------------
#: True when the named entity exists in the model.
IF_CONDITIONS: tuple[str, ...] = (
    "NODE", "BEAM", "ELEMENT", "SOLID", "REST", "MATERIAL", "PROPERTY",
    "COMPOSITE", "OFFSET", "LOAD", "COMB", "SPRING", "SYST", "RESULTS",
)

# --- #LOOP types (documented) --------------------------------------------------
#: Loop over model entities (looptype -> what it iterates).
LOOP_TYPES: dict[str, str] = {
    "NODES": "nodes",
    "BEAMS": "beams",
    "ELEMENTS": "elements",
    "SOLIDS": "solids",
    "RESTRAINT": "nodes with restraints",
    "MATERIAL": "materials",
    "PROPERTY": "defined properties",
    "OFFSETS": "offset types",
    "SYSTEM": "local restraint systems",
    "SPRING": "nodes with springs",
    "LOAD": "load case titles (not results)",
    "COMB": "combination titles (not results)",
    "DEFLECT": "nodes for deflection results",
    "REACTIONS": "nodes with reactions",
    "SPDEFLEC": "beams, for span deflection",
    "AXIAL": "beams, for axial stresses",
    "SPSTRESS": "spring stresses",
}

#: Result loops and their documented ``NEEDS`` options.
RESULT_LOOPS: dict[str, tuple[str, ...]] = {
    "BRESULT": ("FORCES", "DEFLECT", "AXIAL"),
    "ERESULT": ("MOMENT", "FORCE", "STRESS", "S-", "PRINCP-", "WOOD", "Q", "AREA", "NODES"),
    "SOLRESUL": ("STRESSES", "PRINCIPAL", "NODES"),
}

#: Unit choices for ``#SET UNITS LENGTH`` / ``#SET UNITS WEIGHT``.
UNIT_CHOICES: tuple[str, ...] = ("M", "CM", "MM", "IN", "FEET", "USER")

# --- Parameter catalog (documented) -------------------------------------------
# Grouped by entity. Values are the exact parameter tokens (without the leading #).
PARAMETERS: dict[str, tuple[str, ...]] = {
    "node": (
        "NODE_NO", "NODE_X1", "NODE_X2", "NODE_X3",
        "NODE_R1", "NODE_R2", "NODE_R3", "NODE_R4", "NODE_R5", "NODE_R6",
        "NODE_SYSTEM_NO", "NODE_S1", "NODE_S2", "NODE_S3", "NODE_S4", "NODE_S5", "NODE_S6",
    ),
    "beam": (
        "BEAM_NO", "BEAM_JA", "BEAM_JB", "BEAM_JC", "BEAM_BETA", "BEAM_OFFSET_NO",
        "BEAM_RA", "BEAM_RJ",
        "BEAM_M2A", "BEAM_M3A", "BEAM_M2B", "BEAM_M3B",
        "BEAM_V2A", "BEAM_V3A", "BEAM_V2B", "BEAM_V3B",
        "BEAM_PROPERTY_NO", "BEAM_MATERIAL_NO", "BEAM_LENGTH",
        "BEAM_O1A", "BEAM_O2A", "BEAM_O3A", "BEAM_O1B", "BEAM_O2B", "BEAM_O3B",
    ),
    "system": ("SYS_NO", "SYS_JA", "SYS_JB", "SYS_JC",
               "SYS_U1", "SYS_U2", "SYS_U3", "SYS_V1", "SYS_V2", "SYS_V3",
               "SYS_W1", "SYS_W2", "SYS_W3"),
    "element": (
        "ELE_NO", "ELE_TYPE", "ELE_JA", "ELE_JB", "ELE_JC", "ELE_JD",
        "ELE_THICKNESS", "ELE_PROPERTY_NO", "ELE_MATERIAL_NO", "ELE_AREA",
        "ELE_R1", "ELE_R2", "ELE_R3", "ELE_R4",
    ),
    "solid": ("SOLID_NO", "SOLID_JA", "SOLID_JH", "SOLID_MATERIAL_NO",
              "SOLID_NNODES", "SOLID_VOLUME"),
    "offset": ("OFF_NO", "OFF_TYPE", "OFF_X1A", "OFF_X2A", "OFF_X3A",
               "OFF_X1B", "OFF_X2B", "OFF_X3B"),
    "material": ("MAT_NO", "MAT_E", "MAT_PR", "MAT_DENSITY", "MAT_ALPHA", "MAT_G", "MAT_NAME"),
    "property": (
        "PROP_DEF", "PROP_NO", "PROP_A", "PROP_I2", "PROP_I3", "PROP_J",
        "PROP_SF2", "PROP_SF3", "PROP_TYPE", "PROP_MATERIAL_NO", "PROP_SEC_TABLE_TYPE",
        "PROP_CWIDTH", "PROP_CHEIGHT", "PROP_CDIST", "PROP_CERATIO", "PROP_CMAT_NO",
        "PROP_COMPOSITE", "PROP_TNAME_TABLE", "PROP_NAME_TABLE", "PROP_MAJOR",
        "PROP_H", "PROP_TW", "PROP_TF", "PROP_TFD", "PROP_TFUR", "PROP_TFDR",
        "PROP_BF", "PROP_BFUL", "PROP_BFUR", "PROP_BFD", "PROP_BFDL", "PROP_BFDR",
        "PROP_B", "PROP_T", "PROP_RAD", "PROP_DIS", "PROP_H2", "PROP_TW2",
        "PROP_BF2", "PROP_T1", "PROP_B1", "PROP_T2", "PROP_B2", "PROP_LIP",
    ),
    "combination": ("COMB_NO", "COMB_NAME",
                    "COMB_L1", "COMB_L16", "COMB_F1", "COMB_F16"),
    "load": ("LOAD_NO", "LOAD_NAME"),
    "deflection": ("DEFL_X1", "DEFL_X2", "DEFL_X3", "DEFL_X4", "DEFL_X5", "DEFL_X6"),
    "beam_result": ("BRES_AX", "BRES_V2", "BRES_V3", "BRES_MT", "BRES_M2", "BRES_M3",
                    "BRES_AXB", "BRES_V2B", "BRES_V3B", "BRES_MTB", "BRES_M2B", "BRES_M3B",
                    "BRES_P", "BRES_PA", "BRES_PO2", "BRES_PO3", "BRES_DX2", "BRES_DX3"),
    "reaction": ("REAC_X1", "REAC_X2", "REAC_X3", "REAC_X4", "REAC_X5", "REAC_X6",
                 "REAC_X1NEG", "REAC_X2NEG", "REAC_X3NEG",
                 "REAC_X4NEG", "REAC_X5NEG", "REAC_X6NEG"),
    "element_result": (
        "ERES_MX", "ERES_MY", "ERES_MXY", "ERES_MXA", "ERES_MYA", "ERES_MXYA",
        "ERES_FX", "ERES_FY", "ERES_FXY", "ERES_FXA", "ERES_FYA", "ERES_FXYA",
        "ERES_SX", "ERES_SY", "ERES_SXY", "ERES_SXA", "ERES_SYA", "ERES_SXYA",
        "ERES_PMX", "ERES_PMN", "ERES_SMX", "ERES_ANG",
        "ERES_PMXA", "ERES_PMNA", "ERES_SMXA", "ERES_ANGA",
        "ERES_PX", "ERES_PN", "ERES_SM", "ERES_AN",
        "ERES_X", "ERES_Y", "ERES_QX", "ERES_QY", "ERES_QXA", "ERES_QYA",
        "ERES_ASX", "ERES_ASY", "ERES_AXA", "ERES_AYA", "ERES_AX", "ERES_AY",
    ),
    "solid_result": ("SRES_SX", "SRES_SY", "SRES_SZ", "SRES_SXY", "SRES_SYZ", "SRES_SZX",
                     "SRES_SXA", "SRES_SYA", "SRES_SZA",
                     "SRES_XYA", "SRES_YZA", "SRES_ZXA"),
    "spring_result": ("SPRES_X1", "SPRES_X2", "SPRES_X3", "SPRES_X4", "SPRES_X5", "SPRES_X6",
                      "SPRES_X1NEG", "SPRES_X2NEG", "SPRES_X3NEG",
                      "SPRES_X4NEG", "SPRES_X5NEG", "SPRES_X6NEG"),
    "global": (
        "_HIBEAM", "_BEAM_NUMBER", "_HINODE", "_NODE_NUMBER", "_ELE_NUMBER",
        "_HISOLID", "_SOLID_NUMBER", "_HIPROPERTY", "_PROPERTY_NUMBER",
        "_TYPE_OF_MODEL", "_SYSTEMS_NUMBER", "_SPRINGS_EXIST", "_SLAVE_HI",
        "_MATERIAL_NO", "_WUNITS", "_LUNITS", "_TITLE",
    ),
}


def param(name: str) -> str:
    """Return the ``#NAME`` token for a parameter name."""
    return f"#{name}"


class ReportTemplate:
    """A small, correct builder for STBatch report files."""

    def __init__(self) -> None:
        self._sections: list[str] = []     # [SECTIONS] content
        self._body: list[str] = []         # [REPORT] content

    # --- [SECTIONS] -----------------------------------------------------------
    def section_type(self, type_name: str, format_lines: list[str]) -> ReportTemplate:
        self._sections.append(f"#TYPE {type_name}")
        self._sections.extend(format_lines)
        self._sections.append("#END TYPE")
        return self

    # --- [REPORT] body --------------------------------------------------------
    def line(self, text: str) -> ReportTemplate:
        self._body.append(text)
        return self

    def loop(self, loop_type: str, body_lines: list[str], needs: list[str] | None = None) -> ReportTemplate:
        head = f"#LOOP {loop_type}"
        if needs:
            head += " NEEDS " + " ".join(needs)
        self._body.append(head)
        self._body.extend(body_lines)
        self._body.append("#ENDLOOP")
        return self

    def if_(self, condition: str, body_lines: list[str]) -> ReportTemplate:
        self._body.append(f"#IF {condition}")
        self._body.extend(body_lines)
        self._body.append("#ENDIF")
        return self

    def set_units(self, kind: str, unit: str) -> ReportTemplate:
        # kind = LENGTH | WEIGHT
        self._body.append(f"#SET UNITS {kind} {unit}")
        return self

    def set_format(self, *formats: str) -> ReportTemplate:
        self._body.append("#SET FORMAT " + " ".join(formats))
        return self

    def set_zero(self, yes: bool = True) -> ReportTemplate:
        self._body.append(f"#SET ZERO {'YES' if yes else 'NO'}")
        return self

    # --- rendering -----------------------------------------------------------
    def render(self) -> str:
        parts: list[str] = []
        if self._sections:
            parts.append("[SECTIONS]")
            parts.extend(self._sections)
        parts.append("[REPORT]")
        parts.extend(self._body)
        parts.append("[END]")
        return "\n".join(parts) + "\n"

    def write(self, path) -> None:
        Path(path).write_text(self.render(), encoding="ascii", newline="\r\n")


# --- Convenience: a full "dump the model" template ----------------------------
def full_model_template() -> ReportTemplate:
    """A report that emits nodes, restraints, materials, properties, beams,
    springs, load titles, deflections, beam forces and reactions as delimited rows.

    Mirrors the worked example in ``stbatch.chm``, including a heading line before
    every block so the result parser never merges sections. Loop-type spellings
    use the example's plural forms (``RESTRAINTS``, ``MATERIALS``, ``LOADS``,
    ``BRESULTS``), which the parser also accepts.
    """
    r = ReportTemplate()
    r.set_zero(True)

    r.line("NODES")
    r.loop("NODES", ["#NODE_NO , #NODE_X1 , #NODE_X2 , #NODE_X3"])

    r.line("#IF REST")
    r.line("RESTRAINTS")
    r.loop("RESTRAINTS", ["#NODE_NO , #NODE_R1 , #NODE_R2 , #NODE_R3 , "
                          "#NODE_R4 , #NODE_R5 , #NODE_R6 , #NODE_SYSTEM_NO"])
    r.line("#ENDIF")

    r.line("MATERIALS")
    r.loop("MATERIALS", ['#MAT_NO , "#MAT_NAME" , #MAT_E , #MAT_PR , '
                         '#MAT_DENSITY , #MAT_ALPHA , #MAT_G'])

    r.line("PROPERTIES")
    # Direct parameters (not #PROP_DEF) so no [SECTIONS] block is required.
    r.loop("PROPERTIES", ["#PROP_NO , #PROP_TYPE , #PROP_A , #PROP_I2 , #PROP_I3 , #PROP_J"])

    r.line("#IF BEAM")
    r.line("BEAMS")
    r.loop("BEAMS", ["#BEAM_NO , #BEAM_JA , #BEAM_JB , #BEAM_BETA , "
                     "#BEAM_PROPERTY_NO , #BEAM_OFFSET_NO"])
    r.line("#ENDIF")

    r.line("#IF SPRING")
    r.line("SPRINGS")
    r.loop("SPRINGS", ["#NODE_NO , #NODE_S1 , #NODE_S2 , #NODE_S3 , "
                       "#NODE_S4 , #NODE_S5 , #NODE_S6 , #NODE_SYSTEM_NO"])
    r.line("#ENDIF")

    r.line("#IF RESULTS")
    r.line("LOADS")
    r.loop("LOADS", ["#LOAD_NO , #LOAD_NAME"])
    r.line("COMBINATIONS")
    r.loop("COMB", ["#COMB_NO , #COMB_NAME"])

    r.line("DEFLECTIONS")
    r.loop("DEFLECTION", [
        "#LOOP BYLOAD",
        "#NODE_NO , #LOAD_NO , #DEFL_X1 , #DEFL_X2 , #DEFL_X3 , #DEFL_X4 , #DEFL_X5 , #DEFL_X6",
        "#ENDLOOP",
    ])

    r.line("#IF BEAM")
    r.line("BEAM RESULTS")
    r.loop("BRESULTS", [
        "#LOOP BYLOAD",
        # stbatch.chm example: inside BYLOAD the plain names are the forces at JA,
        # the B-suffixed ones at JB - one line per beam end.
        "#BEAM_NO , #LOAD_NO , #BEAM_JA , #BRES_AX , #BRES_V2 , #BRES_V3 , #BRES_MT , #BRES_M2 , "
        "#BRES_M3",
        "#BEAM_NO , #LOAD_NO , #BEAM_JB , #BRES_AXB , #BRES_V2B , #BRES_V3B , #BRES_MTB , "
        "#BRES_M2B , #BRES_M3B",
        "#ENDLOOP",
    ], needs=["FORCES"])
    r.line("#ENDIF")

    r.line("REACTIONS")
    r.loop("REACTIONS", [
        "#LOOP BYLOAD",
        "#NODE_NO , #LOAD_NO , #REAC_X1 , #REAC_X2 , #REAC_X3 , #REAC_X4 , #REAC_X5 , #REAC_X6",
        "#ENDLOOP",
    ])
    r.line("#ENDIF")

    return r

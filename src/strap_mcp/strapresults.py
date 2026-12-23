"""Read a solved model's results through STBatch and combine load cases.

Why this exists: on the licensed laptop the batch SOLVE does not finish, but a
model solved in STRAP is read back reliably with ``MODEL n`` + ``REPORT`` (the
reactions of five test models matched their loads exactly). And
``/ LOAD COMBINATIONS`` in an ASCII loads file gives zero load, so the MCP
combines load cases itself (linear superposition - valid for linear models; not
for P-Delta, one-way springs or other non-linear options).

Report grammar (stbatch.chm "Report - parameters"): inside a result loop the
``#LOOP BYLOAD`` gives one row per load case - or per *combination* when
combinations are defined in STRAP Results, so :func:`results_template` also
lists the combination titles and :func:`read_results` reports which one it got.
Beam end forces: plain names at JA, ``B``-suffixed at JB (one line per end, as
in the help's example).
"""

from __future__ import annotations

from dataclasses import dataclass, field

UNITS_LENGTH = ("M", "CM", "MM", "IN", "FEET")
UNITS_WEIGHT = ("TON", "KG", "KN", "GRAM", "POUND", "KIP", "NEWTON")


def results_template(beams: bool = True, deflections: bool = True, elements: bool = False,
                     length_unit: str | None = None, weight_unit: str | None = None) -> str:
    lines = ["[REPORT]", "#SET ZERO YES"]
    if length_unit:
        if length_unit.upper() not in UNITS_LENGTH:
            raise ValueError(f"length_unit must be one of {UNITS_LENGTH}")
        lines.append(f"#SET UNITS LENGTH {length_unit.upper()}")
    if weight_unit:
        if weight_unit.upper() not in UNITS_WEIGHT:
            raise ValueError(f"weight_unit must be one of {UNITS_WEIGHT}")
        lines.append(f"#SET UNITS WEIGHT {weight_unit.upper()}")
    lines += ["#IF RESULTS",
              "LOADS", "#LOOP LOADS", "#LOAD_NO , #LOAD_NAME", "#ENDLOOP",
              "#IF COMB", "COMBINATIONS", "#LOOP COMB", "#COMB_NO , #COMB_NAME", "#ENDLOOP",
              "#ENDIF",
              "REACTIONS", "#LOOP REACTIONS", "#LOOP BYLOAD",
              "#NODE_NO , #LOAD_NO , #REAC_X1 , #REAC_X2 , #REAC_X3 , #REAC_X4 , #REAC_X5 , "
              "#REAC_X6", "#ENDLOOP", "#ENDLOOP"]
    if deflections:
        lines += ["DEFLECTIONS", "#LOOP DEFLECTION", "#LOOP BYLOAD",
                  "#NODE_NO , #LOAD_NO , #DEFL_X1 , #DEFL_X2 , #DEFL_X3 , #DEFL_X4 , #DEFL_X5 , "
                  "#DEFL_X6", "#ENDLOOP", "#ENDLOOP"]
    if beams:
        lines += ["#IF BEAM", "BEAM RESULTS", "#LOOP BRESULTS NEEDS FORCES", "#LOOP BYLOAD",
                  "#BEAM_NO , #LOAD_NO , #BEAM_JA , #BRES_AX , #BRES_V2 , #BRES_V3 , #BRES_MT , "
                  "#BRES_M2 , #BRES_M3",
                  "#BEAM_NO , #LOAD_NO , #BEAM_JB , #BRES_AXB , #BRES_V2B , #BRES_V3B , "
                  "#BRES_MTB , #BRES_M2B , #BRES_M3B",
                  "#ENDLOOP", "#ENDLOOP", "#ENDIF"]
    if elements:
        lines += ["ELEMENT RESULTS", "#LOOP ERESULTS NEEDS MOMENT", "#LOOP BYLOAD",
                  "#ELE_NO , #LOAD_NO , #ERES_MX , #ERES_MY , #ERES_MXY", "#ENDLOOP", "#ENDLOOP"]
    lines += ["#ENDIF", "[END]"]
    return "\n".join(lines) + "\n"


def _num(x: str) -> float:
    return float(x.replace("D", "E").replace("d", "e"))


@dataclass
class Results:
    loads: dict[int, str] = field(default_factory=dict)
    combinations: dict[int, str] = field(default_factory=dict)
    reactions: dict[tuple[int, int], list[float]] = field(default_factory=dict)  # (node, case)
    deflections: dict[tuple[int, int], list[float]] = field(default_factory=dict)
    beam_ends: dict[tuple[int, int], list[list[float]]] = field(default_factory=dict)
    # (beam, case) -> [[node, AX, V2, V3, MT, M2, M3] at JA, [...] at JB]
    elements: dict[tuple[int, int], list[float]] = field(default_factory=dict)
    skipped_rows: int = 0

    @property
    def by_combination(self) -> bool:
        """True when BYLOAD gave combinations (combinations defined in STRAP)."""
        return bool(self.combinations)

    def cases(self) -> list[int]:
        found = {c for _, c in self.reactions} | {c for _, c in self.beam_ends}
        return sorted(found)

    @property
    def has_rows(self) -> bool:
        """False when the report stopped after its list of load cases."""
        return bool(self.reactions or self.deflections or self.beam_ends or self.elements)

    def require_rows(self) -> None:
        if not self.has_rows:
            raise ValueError("the results file has no result rows (only headings"
                             + (f" and {len(self.loads)} load case name(s)" if self.loads else "")
                             + "): the report run stopped before writing them, or the model "
                             "has no results")

    def remarks(self) -> list[str]:
        """Things that are possible but suspicious in results of a loaded model."""
        out = []
        for what, rows in (("reactions", self.reactions), ("deflections", self.deflections)):
            if rows and not any(any(v) for v in rows.values()):
                out.append(f"all {what} are exactly zero in every load case: check that the "
                           "model has loads and that its solution is valid")
        return out


def parse_results(text: str, delimiter: str = ",") -> Results:
    r = Results()
    section = None
    for raw in text.splitlines():
        line = raw.strip().strip("﻿")
        if not line:
            continue
        cells = [c.strip() for c in line.split(delimiter)]
        if len(cells) == 1:
            section = cells[0].upper()
            continue
        try:
            if section == "LOADS":
                r.loads[int(_num(cells[0]))] = cells[1]
            elif section == "COMBINATIONS":
                r.combinations[int(_num(cells[0]))] = cells[1]
            elif section == "REACTIONS":
                r.reactions[(int(_num(cells[0])), int(_num(cells[1])))] = [_num(c) for c in cells[2:8]]
            elif section == "DEFLECTIONS":
                r.deflections[(int(_num(cells[0])), int(_num(cells[1])))] = [_num(c) for c in cells[2:8]]
            elif section == "BEAM RESULTS":
                key = (int(_num(cells[0])), int(_num(cells[1])))
                r.beam_ends.setdefault(key, []).append([_num(c) for c in cells[2:9]])
            elif section == "ELEMENT RESULTS":
                r.elements[(int(_num(cells[0])), int(_num(cells[1])))] = [_num(c) for c in cells[2:5]]
            else:
                r.skipped_rows += 1
        except (IndexError, ValueError):
            r.skipped_rows += 1
    return r


def reaction_sums(r: Results) -> dict[int, list[float]]:
    """Sum of reactions X1..X6 per load case (or combination)."""
    out: dict[int, list[float]] = {}
    for (_node, case), vals in r.reactions.items():
        acc = out.setdefault(case, [0.0] * 6)
        for i, v in enumerate(vals[:6]):
            acc[i] += v
    return {c: [round(v, 6) for v in vals] for c, vals in sorted(out.items())}


def parse_combinations(spec) -> list[dict]:
    """[{name, factors: {case: factor}}] from a list of such dicts or of STRAP
    paste lines ('1 1.4 2 1.6')."""
    out = []
    for k, item in enumerate(spec or [], 1):
        if isinstance(item, str):
            t = item.split()
            if len(t) % 2:
                raise ValueError(f"combination {item!r}: pairs of 'case factor' expected")
            factors = {int(t[i]): float(t[i + 1]) for i in range(0, len(t), 2)}
            out.append({"name": f"C{k}", "factors": factors})
        elif isinstance(item, dict):
            factors = item.get("factors") or {}
            factors = {int(c): float(f) for c, f in dict(factors).items()}
            if not factors:
                raise ValueError(f"combination {item!r} has no factors")
            out.append({"name": str(item.get("name") or f"C{k}"), "factors": factors})
        else:
            raise ValueError("combinations: give dicts {name, factors:{case: factor}} or "
                             "strings '1 1.4 2 1.6'")
    return out


def strap_paste_text(combos: list[dict]) -> str:
    """The text to paste in STRAP Results 'Define/revise combinations'
    (manual 12.1.6.3): 'TITLE name' then 'case factor case factor ...'."""
    lines = []
    for c in combos:
        lines.append(f"TITLE  {c['name']}")
        lines.append("  ".join(f"{case}  {factor:g}" for case, factor in sorted(c["factors"].items())))
    return "\n".join(lines) + "\n"


def combine(r: Results, combos: list[dict]) -> dict:
    """Linear superposition of the load-case results. Refuses when the report
    gave combinations instead of cases (combinations defined in STRAP)."""
    if r.by_combination:
        raise ValueError("the report rows are STRAP combinations (combinations are defined in "
                         "this model's Results), not load cases: remove them in STRAP or read "
                         "them directly instead of combining here")
    r.require_rows()
    cases = set(r.cases())
    out: dict = {}
    for c in combos:
        missing = sorted(set(c["factors"]) - cases)
        if missing:
            raise ValueError(f"combination {c['name']}: load case(s) {missing} not in the results")
        f = c["factors"]
        reac: dict[int, list[float]] = {}
        for (node, case), vals in r.reactions.items():
            if case in f:
                acc = reac.setdefault(node, [0.0] * 6)
                for i, v in enumerate(vals[:6]):
                    acc[i] += f[case] * v
        beams: dict[int, list[list[float]]] = {}
        for (beam, case), ends in r.beam_ends.items():
            if case in f:
                acc = beams.setdefault(beam, [[e[0]] + [0.0] * 6 for e in ends])
                for k, e in enumerate(ends):
                    for i in range(1, 7):
                        acc[k][i] += f[case] * e[i]
        defl: dict[int, list[float]] = {}
        for (node, case), vals in r.deflections.items():
            if case in f:
                acc = defl.setdefault(node, [0.0] * 6)
                for i, v in enumerate(vals[:6]):
                    acc[i] += f[case] * v
        out[c["name"]] = {
            "factors": c["factors"],
            "reaction_sum": [round(sum(v[i] for v in reac.values()), 6) for i in range(6)],
            "reactions": {n: [round(x, 6) for x in v] for n, v in sorted(reac.items())},
            "beam_ends": {b: [[round(x, 6) for x in e] for e in v] for b, v in sorted(beams.items())},
            "deflections": {n: [round(x, 6) for x in v] for n, v in sorted(defl.items())},
        }
    return out


BEAM_FIELDS = ("AX", "V2", "V3", "MT", "M2", "M3")


def envelope(combined: dict) -> dict:
    """Max/min of each beam end force over the combinations."""
    env: dict[int, dict] = {}
    for name, res in combined.items():
        for beam, ends in res["beam_ends"].items():
            e = env.setdefault(beam, {})
            for end_i, end in enumerate(ends):
                label = "JA" if end_i == 0 else "JB"
                for i, fld in enumerate(BEAM_FIELDS, 1):
                    key = f"{fld}_{label}"
                    lo, hi = e.get(key, (None, None))
                    v = end[i]
                    if lo is None or v < lo[0]:
                        lo = (v, name)
                    if hi is None or v > hi[0]:
                        hi = (v, name)
                    e[key] = (lo, hi)
    return {b: {k: {"min": lo[0], "min_by": lo[1], "max": hi[0], "max_by": hi[1]}
                for k, (lo, hi) in sorted(vals.items())} for b, vals in sorted(env.items())}


# --- tables for BEAMD / ColW / Found -----------------------------------------------
def _series(r: Results, combos: list[dict]) -> list[tuple[str, dict, dict]]:
    """(label, reactions {node: vals}, beam_ends {beam: ends}) per load case and
    per combination computed here."""
    out = []
    for case in r.cases():
        label = r.loads.get(case) or r.combinations.get(case) or f"case {case}"
        out.append((f"{case} {label}",
                    {n: v for (n, c), v in r.reactions.items() if c == case},
                    {b: e for (b, c), e in r.beam_ends.items() if c == case}))
    if combos:
        for name, res in combine(r, combos).items():
            out.append((name, res["reactions"], res["beam_ends"]))
    return out


def design_tables(r: Results, beamd: dict, combos: list[dict] | None = None) -> dict:
    """Column reactions and beam end forces along each BEAMD continuous beam.

    beamd = the 'beamd' part of an autostrap_convert report (with STRAP member
    and support-node numbers). Values are STRAP's member end forces at JA/JB as
    written by STBatch (its sign convention); stations are metres along the
    continuous beam."""
    r.require_rows()
    series = _series(r, combos or [])
    columns = []
    for c in beamd.get("columns", []):
        node = c.get("support_node")
        row = {"name": c["name"], "node": node, "center": c["center"], "reactions": {}}
        if node is not None:
            for label, reac, _ in series:
                if node in reac:
                    row["reactions"][label] = [round(x, 4) for x in reac[node]]
        columns.append(row)
    beams = []
    for b in beamd.get("beams", []):
        for level, members in (b.get("members") or {}).items():
            entry = {"name": b["name"], "level": level, "length_m": b["length_m"],
                     "spans_m": b.get("spans_m"), "results": {}}
            for label, _, ends_by_beam in series:
                points = []
                for m in members:
                    ends = ends_by_beam.get(m["member"])
                    if not ends or len(ends) < 2:
                        continue
                    start = m["from_m"]
                    ja, jb = ends[0], ends[1]
                    first, second = (jb, ja) if m["reversed"] else (ja, jb)
                    points.append({"member": m["member"], "at_m": start, "end": "JB" if m["reversed"] else "JA",
                                   **dict(zip(BEAM_FIELDS, [round(x, 4) for x in first[1:7]]))})
                    points.append({"member": m["member"], "at_m": None, "end": "JA" if m["reversed"] else "JB",
                                   **dict(zip(BEAM_FIELDS, [round(x, 4) for x in second[1:7]]))})
                # station of each member's far end = start of the next member (or the beam end)
                starts = [m["from_m"] for m in members] + [b["length_m"]]
                k = 0
                for i, m in enumerate(members):
                    if not ends_by_beam.get(m["member"]):
                        continue
                    points[2 * k + 1]["at_m"] = starts[i + 1]
                    k += 1
                if points:
                    entry["results"][label] = {
                        "points": points,
                        "M2": [min(p["M2"] for p in points), max(p["M2"] for p in points)],
                        "M3": [min(p["M3"] for p in points), max(p["M3"] for p in points)],
                        "V2_abs_max": max(abs(p["V2"]) for p in points),
                        "V3_abs_max": max(abs(p["V3"]) for p in points),
                    }
            beams.append(entry)
    return {"columns": columns, "beams": beams,
            "notes": ["beam values are STRAP member end forces at JA/JB (STRAP's sign "
                      "convention), placed at their station along the continuous beam",
                      "moments between member ends are not in the report: for long members "
                      "use beam_piece_length in autostrap_convert so results exist along spans"]}

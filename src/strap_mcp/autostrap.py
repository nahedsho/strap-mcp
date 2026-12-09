"""AutoSTRAP support: DXF inspection, readiness audit, and dxf.ini authoring.

AutoSTRAP converts a DXF drawing into a STRAP model. That conversion is an
*interactive* step in the AutoSTRAP program (the user identifies the layers that
hold beams / columns / walls / contours and corrects the auto-detected
elements); there is no documented headless CLI that turns a DXF into a model
unattended. See ``research/chm/autostrap/*``.

What *is* file-based, and therefore useful headless, is everything the quality
of that conversion depends on -- all of which lives in the DXF itself:

* each element type must be on its **own layer**
  (``how_to_prepare_the_dxf_file.htm``);
* **beams / walls** are found as *parallel line* pairs; too close / too far is
  rejected;
* **columns** must be *closed shapes* (lines are ignored);
* **beam / opening heights** come from ``TEXT`` like ``20/70`` or ``20x70``;
* **slabs** are meshed inside closed *contour* spaces.

This module reads a DXF (plain-text ASCII variant -- the dominant case, and the
one ``dxf.ini`` emits) with no third-party dependency, summarises its layers and
entities, and audits it against those documented rules so the one interactive
step in AutoSTRAP starts from a clean drawing. It never launches AutoSTRAP.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

# Entity types that read as a single straight segment (beam / wall candidates
# are found among these as *parallel pairs*).
_LINE_ENTITIES = frozenset({"LINE"})
# Entity types that can describe a closed shape (column candidates).
_POLY_ENTITIES = frozenset({"LWPOLYLINE", "POLYLINE"})
_CLOSED_ENTITIES = frozenset({"CIRCLE"})
_TEXT_ENTITIES = frozenset({"TEXT", "MTEXT"})

# LWPOLYLINE / POLYLINE "closed" flag: bit 1 of group code 70.
_CLOSED_FLAG = 1


@dataclass
class Entity:
    """A single DXF entity, reduced to what the audit needs."""

    type: str
    layer: str
    closed: bool = False
    text: str | None = None


@dataclass
class DxfSummary:
    """Structured view of a parsed DXF drawing."""

    path: str
    declared_layers: list[str] = field(default_factory=list)   # from the LAYER table
    entity_count: int = 0
    by_layer: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    text_samples: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    @property
    def used_layers(self) -> list[str]:
        return sorted(self.by_layer)

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "entity_count": self.entity_count,
            "declared_layers": sorted(self.declared_layers),
            "used_layers": self.used_layers,
            "by_layer": {
                layer: dict(sorted(counts.items()))
                for layer, counts in sorted(self.by_layer.items())
            },
            "text_samples": {
                layer: samples for layer, samples in sorted(self.text_samples.items())
            },
        }


def _iter_pairs(lines: list[str]):
    """Yield (group_code, value) pairs from DXF tag lines.

    ASCII DXF is a flat stream of alternating lines: a group code, then its
    value. Codes that are not integers are skipped defensively (malformed or
    binary files will simply yield little).
    """
    i = 0
    n = len(lines)
    while i + 1 < n:
        code_raw = lines[i].strip()
        value = lines[i + 1].rstrip("\n").rstrip("\r")
        i += 2
        try:
            code = int(code_raw)
        except ValueError:
            # Resync: step one line and keep scanning.
            i -= 1
            continue
        yield code, value


def parse_dxf(path: Path, max_text_samples: int = 8) -> DxfSummary:
    """Parse an ASCII DXF into a :class:`DxfSummary`.

    Reads leniently: the file is treated as the user's own CAD data, but we
    never execute anything from it and tolerate truncation / unknown tags.
    """
    raw = path.read_text(encoding="latin-1", errors="replace").splitlines()
    summary = DxfSummary(path=str(path))

    section = None          # current SECTION name (HEADER/TABLES/ENTITIES/...)
    in_layer_table = False  # inside a LAYER table record
    cur = None              # entity being accumulated
    cur_type_is_entity = False

    def flush(entity: Entity | None) -> None:
        if entity is None:
            return
        summary.entity_count += 1
        summary.by_layer[entity.layer][entity.type] += 1
        if entity.text:
            bucket = summary.text_samples[entity.layer]
            if len(bucket) < max_text_samples:
                bucket.append(entity.text)

    for code, value in _iter_pairs(raw):
        if code == 0:
            # Start of a new entity / record -> flush the previous entity.
            if cur_type_is_entity:
                flush(cur)
            cur = None
            cur_type_is_entity = False

            if value == "SECTION":
                section = None  # name arrives on the next code-2 pair
            elif value == "ENDSEC":
                section = None
                in_layer_table = False
            elif value == "LAYER" and section == "TABLES":
                in_layer_table = True
            elif section == "ENTITIES":
                cur = Entity(type=value, layer="0")
                cur_type_is_entity = True
            else:
                in_layer_table = in_layer_table and value == "LAYER"
            continue

        if code == 2 and section is None:
            section = value  # SECTION name
            continue

        if in_layer_table and code == 2:
            summary.declared_layers.append(value)
            continue

        if cur is None:
            continue

        # Accumulating an entity's attributes.
        if code == 8:
            cur.layer = value
        elif code == 70:
            try:
                if int(value) & _CLOSED_FLAG:
                    cur.closed = True
            except ValueError:
                pass
        elif code in (1,) and cur.type in _TEXT_ENTITIES:
            cur.text = value

    if cur_type_is_entity:
        flush(cur)

    if not summary.declared_layers:
        summary.declared_layers = summary.used_layers
    return summary


# --- Readiness audit ---------------------------------------------------------

_HEIGHT_HINT = ("/", "x", "X")


def _layer_role_hint(layer: str, counts: Counter) -> str:
    """A soft guess at what a layer *looks* like, from its content.

    Naming conventions are site-specific, so this reports composition, not a
    verdict: the user still assigns layers in AutoSTRAP.
    """
    lines = sum(counts[t] for t in _LINE_ENTITIES)
    polys = sum(counts[t] for t in _POLY_ENTITIES | _CLOSED_ENTITIES)
    texts = sum(counts[t] for t in _TEXT_ENTITIES)
    total = sum(counts.values())
    parts = []
    if lines:
        parts.append(f"{lines} line(s) -> beam/wall candidates")
    if polys:
        parts.append(f"{polys} closed shape(s) -> column/contour candidates")
    if texts:
        parts.append(f"{texts} text(s) -> dimension/height labels")
    if not parts:
        parts.append(f"{total} other entity(ies)")
    return "; ".join(parts)


@dataclass
class Finding:
    level: str   # "pass" | "warn" | "fail"
    message: str

    def as_dict(self) -> dict:
        return {"level": self.level, "message": self.message}


def audit_dxf(summary: DxfSummary) -> list[Finding]:
    """Audit a parsed DXF against AutoSTRAP's documented import rules."""
    findings: list[Finding] = []
    layers = summary.by_layer

    if summary.entity_count == 0:
        findings.append(Finding("fail", "No drawing entities found -- not an ASCII DXF, "
                                         "or the file is empty / binary."))
        return findings

    # Rule: each element type on its own layer. The classic failure is one
    # layer carrying both lines and closed shapes (beams/walls mixed with
    # columns), which AutoSTRAP cannot split cleanly.
    if len(layers) == 1:
        only = next(iter(layers))
        findings.append(Finding(
            "warn",
            f"All {summary.entity_count} entities are on a single layer "
            f"('{only}'). AutoSTRAP identifies element types by layer -- draw "
            f"beams, columns, walls and contours on separate layers.",
        ))

    for layer, counts in sorted(layers.items()):
        lines = sum(counts[t] for t in _LINE_ENTITIES)
        closed = sum(counts[t] for t in _POLY_ENTITIES | _CLOSED_ENTITIES)
        if lines and closed:
            findings.append(Finding(
                "warn",
                f"Layer '{layer}' mixes {lines} line(s) with {closed} closed "
                f"shape(s). Columns (closed shapes) should not share a layer "
                f"with beams/walls (lines).",
            ))

    # Beam-height text hint: TEXT like "20/70" aids height detection.
    height_texts = 0
    for samples in summary.text_samples.values():
        height_texts += sum(1 for s in samples if any(h in s for h in _HEIGHT_HINT))
    any_text = any(summary.text_samples.values())
    if any_text and height_texts == 0:
        findings.append(Finding(
            "warn",
            "Text entities are present but none look like a height label "
            "(e.g. '20/70' or '20x70'); beam/opening heights may not be "
            "detected automatically.",
        ))
    elif height_texts:
        findings.append(Finding(
            "pass",
            f"Found {height_texts} height-style label(s) (e.g. '20/70') for "
            f"automatic beam/opening dimensions.",
        ))

    if len(layers) >= 3:
        findings.append(Finding(
            "pass",
            f"{len(layers)} layers in use -- good separation for assigning "
            f"beams / columns / walls / contours.",
        ))

    return findings

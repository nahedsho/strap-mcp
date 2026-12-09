"""Parse STBatch delimited report output back into structured data.

A STBatch output file is a sequence of sections: a heading line (written
verbatim from the report template) followed by data rows whose parameters were
substituted by the model data. The parser below splits on blank-line-separated
sections and converts each row of a comma/other-delimited body into a dict.

This is deliberately conservative: it never guesses columns. If a template does
not name its columns in a machine-parseable way, callers should supply an
explicit ``columns`` mapping. The safe default is to return the raw text plus a
best-effort tabular parse.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ParsedSection:
    heading: str
    rows: list[list[str]] = field(default_factory=list)

    def as_dicts(self, columns: list[str]) -> list[dict[str, str]]:
        out = []
        for row in self.rows:
            out.append({name: (row[i] if i < len(row) else "") for i, name in enumerate(columns)})
        return out


@dataclass
class ParsedReport:
    sections: list[ParsedSection] = field(default_factory=list)
    raw: str = ""

    def section(self, heading: str) -> ParsedSection | None:
        for sec in self.sections:
            if sec.heading.strip().upper() == heading.strip().upper():
                return sec
        return None


def parse_report(text: str, delimiter: str = ",") -> ParsedReport:
    """Split a STBatch report into sections and parse their rows."""
    report = ParsedReport(raw=text)
    lines = text.splitlines()

    current: ParsedSection | None = None
    for raw_line in lines:
        line = raw_line.strip("﻿").rstrip()
        if not line.strip():
            # blank line terminates the current section
            if current is not None:
                report.sections.append(current)
                current = None
            continue

        # A heading is a line with no delimiter -> a new section title.
        if current is None:
            current = ParsedSection(heading=line)
        else:
            cells = _split_row(line, delimiter)
            # If a line has a single cell and the current section already has
            # rows, treat it as a new heading (report templates may not leave a
            # blank line between sections).
            if len(cells) == 1 and current.rows:
                report.sections.append(current)
                current = ParsedSection(heading=line)
            else:
                current.rows.append(cells)

    if current is not None:
        report.sections.append(current)
    return report


def _split_row(line: str, delimiter: str) -> list[str]:
    """Split a delimited row, stripping surrounding whitespace."""
    return [cell.strip() for cell in line.split(delimiter)]

"""Bounded Liberty group reader for one export cell's power and nominal PVT.

The reader walks direct group/attribute scopes, including balanced braces and
quoted strings. It does not interpret timing tables or validate a foundry library.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re

from zlang.export_profile import ProjectExportError


_TOKENS = re.compile(
    r'\s+|/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|[^\s(){}:;,/"\\]+|.', re.S
)


@dataclass(frozen=True)
class _Group:
    kind: str
    arguments: tuple[str, ...]
    body: tuple[str, ...]

    @property
    def name(self):
        if len(self.arguments) != 1:
            raise ProjectExportError("Liberty group requires one unambiguous name")
        return self.arguments[0].strip('"')


def _close(tokens, start, opening, closing):
    depth = 1
    for index in range(start + 1, len(tokens)):
        if tokens[index] == opening:
            depth += 1
        elif tokens[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    raise ProjectExportError("unbalanced Liberty group")


def _scope(tokens):
    groups, attributes = [], {}
    index = 0
    while index < len(tokens):
        name = tokens[index]
        index += 1
        if index == len(tokens):
            raise ProjectExportError("incomplete Liberty declaration")
        if tokens[index] == "(":
            end = _close(tokens, index, "(", ")")
            arguments = tokens[index + 1 : end]
            index = end + 1
            if index < len(tokens) and tokens[index] == "{":
                end = _close(tokens, index, "{", "}")
                groups.append(_Group(name, arguments, tokens[index + 1 : end]))
                index = end + 1
                continue
        elif tokens[index] == ":":
            index += 1
            start = index
            while index < len(tokens) and tokens[index] != ";":
                index += 1
            attributes.setdefault(name, []).append(tokens[start:index])
        else:
            raise ProjectExportError("invalid Liberty declaration")
        if index >= len(tokens) or tokens[index] != ";":
            raise ProjectExportError("unterminated Liberty statement")
        index += 1
    return groups, attributes


def _attribute(attributes, name):
    values = attributes.get(name, ())
    if len(values) != 1 or len(values[0]) != 1:
        raise ProjectExportError(f"Liberty requires one explicit {name} attribute")
    return values[0][0]


def cell_power_contract(source: str, cell: str):
    """Return supply polarities and the selected cell's owning-library PVT."""
    tokens = tuple(
        token[0]
        for token in _TOKENS.finditer(source)
        if not token[0].isspace() and not token[0].startswith(("//", "/*"))
    )
    roots, _ = _scope(tokens)
    matches = []
    for library in roots:
        if library.kind != "library":
            continue
        cells, attributes = _scope(library.body)
        matches.extend(
            (candidate, attributes)
            for candidate in cells
            if candidate.kind == "cell" and candidate.name == cell
        )
    if len(matches) != 1:
        raise ProjectExportError("Liberty must contain the exact unique SRAM cell")
    selected, library_attributes = matches[0]
    groups, _ = _scope(selected.body)
    supplies = {}
    for group in groups:
        if group.kind != "pg_pin":
            continue
        name = group.name
        if name in supplies:
            raise ProjectExportError("duplicate Liberty supply pin")
        _, attributes = _scope(group.body)
        supplies[name] = _attribute(attributes, "pg_type")
    pvt = {}
    for name in ("nom_process", "nom_voltage", "nom_temperature"):
        try:
            value = float(_attribute(library_attributes, name))
        except ValueError as error:
            raise ProjectExportError("invalid Liberty nominal PVT") from error
        if not math.isfinite(value):
            raise ProjectExportError("nonfinite Liberty nominal PVT")
        pvt[name] = value
    if min(pvt["nom_process"], pvt["nom_voltage"]) <= 0:
        raise ProjectExportError("invalid Liberty process/voltage")
    return supplies, pvt

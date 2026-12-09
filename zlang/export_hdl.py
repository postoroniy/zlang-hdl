"""File-dependency admission for self-contained exported HDL.

This is a lexical guard, not an HDL preprocessor. Export's first format has no
file-include or runtime-file contract. Inspect inactive branches and macro
definitions too; never resolve an ambient file or expand a project macro here.
"""

from __future__ import annotations

import re

from zlang.export_profile import ProjectExportError


_TOKENS = re.compile(
    r"(?P<comment>//[^\n]*|/\*.*?\*/)"
    r'|(?P<string>"(?:\\.|[^"\\])*")'
    r"|(?P<escaped>\\\S+)"
    r"|(?P<paste>``)"
    r"|(?P<directive>`\s*include\b)"
    r"|(?P<identifier>[A-Za-z_$][A-Za-z0-9_$]*)",
    re.S,
)
_FILE_TASKS = frozenset(
    (
        "$readmemh",
        "$readmemb",
        "$writememh",
        "$writememb",
        "$readmempath",
        "$fopen",
        "$fclose",
        "$fread",
        "$fscanf",
        "$fgetc",
        "$ungetc",
        "$fgets",
        "$fseek",
        "$ftell",
        "$rewind",
        "$fflush",
        "$feof",
        "$ferror",
        "$fdisplay",
        "$fwrite",
        "$fstrobe",
        "$fmonitor",
        "$system",
        "$getenv",
    )
)


def validate_export_hdl(source: str) -> None:
    """Reject implicit file dependencies before publishing a prepared project.

    Strings, comments and escaped identifiers are not executable file tasks.
    Token pasting is refused because it can construct a dependency directive or
    system task that a lexical guard cannot inspect. Ordinary self-contained
    macros, conditionals and declared black boxes remain supported.
    """
    for token in _TOKENS.finditer(source):
        kind = token.lastgroup
        if kind in {"directive", "paste"} or (
            kind == "identifier" and token[0] in _FILE_TASKS
        ):
            raise ProjectExportError(
                "export requires self-contained HDL: includes, file/system tasks "
                "and macro token pasting are not supported; inline the dependency "
                "in the project's locked HDL sources"
            )

"""Stable, backend-independent compiler diagnostics.

The public exception classes in ZLang historically exposed only their message.
``DiagnosticError`` deliberately preserves that API: ``str(error)`` is exactly
the message passed to the constructor, while structured consumers can inspect
the attached :class:`Diagnostic` or request deterministic JSON from ``zlang``.
"""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass, replace
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from zlang.source import SourceOrigin


DIAGNOSTIC_SCHEMA = "zlang-diagnostic-v1"
COMBINATIONAL_CYCLE = "ZL-SEMANTIC-COMBINATIONAL-CYCLE"


@dataclass(frozen=True)
class DiagnosticEdit:
    """One exact current-source edit owned by a compiler diagnostic."""

    origin: SourceOrigin
    replacement: str

    def __post_init__(self) -> None:
        if not isinstance(self.replacement, str):
            raise TypeError("diagnostic edit replacement must be a string")
        if self.origin.source_unit is None or self.origin.digest is None:
            raise ValueError(
                "machine-applicable diagnostic edits require source identity"
            )


@dataclass(frozen=True)
class DiagnosticFix:
    """One atomic machine-applicable fix, potentially containing many edits."""

    title: str
    edits: tuple[DiagnosticEdit, ...]

    def __post_init__(self) -> None:
        if not self.title:
            raise ValueError("diagnostic fix title must not be empty")
        if not self.edits:
            raise ValueError("diagnostic fix requires at least one edit")
        if any(not isinstance(edit, DiagnosticEdit) for edit in self.edits):
            raise TypeError("diagnostic fix edits must be DiagnosticEdit records")


@dataclass(frozen=True)
class Diagnostic:
    """One stable compiler diagnostic independent of its presentation."""

    code: str
    message: str
    primary: SourceOrigin | None = None
    notes: tuple[str, ...] = ()
    fixes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.code:
            raise ValueError("diagnostic code must not be empty")
        if not self.message:
            raise ValueError("diagnostic message must not be empty")
        if any(not item for item in (*self.notes, *self.fixes)):
            raise ValueError("diagnostic notes and fixes must not be empty")

    @property
    def display_message(self) -> str:
        """Show the repair alongside the cycle path in text and editor diagnostics."""
        if self.code == COMBINATIONAL_CYCLE and self.fixes:
            return f"{self.message}. {self.fixes[0]}"
        return self.message

    def to_dict(self) -> dict[str, Any]:
        """Return the versioned public JSON representation."""

        return {
            "schema": DIAGNOSTIC_SCHEMA,
            "severity": "error",
            "code": self.code,
            "message": self.message,
            "primary": (
                None if self.primary is None else self.primary.to_data()
            ),
            "notes": list(self.notes),
            "fixes": list(self.fixes),
        }

    def to_json(self) -> str:
        """Render deterministic compact JSON suitable for one CLI line."""

        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Diagnostic":
        """Validate and restore the versioned public representation."""

        if data.get("schema") != DIAGNOSTIC_SCHEMA:
            raise ValueError("unsupported diagnostic schema")
        if data.get("severity") != "error":
            raise ValueError("diagnostic severity must be 'error'")
        code = data.get("code")
        message = data.get("message")
        primary_data = data.get("primary")
        notes = data.get("notes")
        fixes = data.get("fixes")
        if not isinstance(code, str) or not isinstance(message, str):
            raise ValueError("diagnostic code and message must be strings")
        if primary_data is not None and not isinstance(primary_data, Mapping):
            raise ValueError("diagnostic primary origin must be an object or null")
        if (
            not isinstance(notes, list)
            or any(not isinstance(item, str) for item in notes)
            or not isinstance(fixes, list)
            or any(not isinstance(item, str) for item in fixes)
        ):
            raise ValueError("diagnostic notes and fixes must be string arrays")
        return cls(
            code,
            message,
            (
                None
                if primary_data is None
                else SourceOrigin.from_data(primary_data)
            ),
            tuple(notes),
            tuple(fixes),
        )

    @classmethod
    def from_json(cls, payload: str) -> "Diagnostic":
        """Restore one diagnostic from JSON."""

        data = json.loads(payload)
        if not isinstance(data, Mapping):
            raise ValueError("diagnostic JSON must contain an object")
        return cls.from_dict(data)


class DiagnosticError(ValueError):
    """A legacy-compatible exception carrying one structured diagnostic."""

    default_code = "ZL-ERROR-001"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        primary: SourceOrigin | None = None,
        notes: Iterable[str] = (),
        fixes: Iterable[str] = (),
        machine_fixes: Iterable[DiagnosticFix] = (),
        physical_source: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic(
            code or self.default_code,
            message,
            primary,
            tuple(notes),
            tuple(fixes),
        )
        self.machine_fixes = tuple(machine_fixes)
        self.physical_source = physical_source
        if any(
            not isinstance(fix, DiagnosticFix) for fix in self.machine_fixes
        ):
            raise TypeError(
                "machine-applicable fixes must be DiagnosticFix records"
            )

    @property
    def code(self) -> str:
        return self.diagnostic.code

    @property
    def primary(self) -> SourceOrigin | None:
        return self.diagnostic.primary

    @property
    def notes(self) -> tuple[str, ...]:
        return self.diagnostic.notes

    @property
    def fixes(self) -> tuple[str, ...]:
        return self.diagnostic.fixes


def attach_diagnostic_origin(
    error: DiagnosticError, origin: SourceOrigin | None,
) -> None:
    """Fill a missing location without replacing a more specific inner failure."""

    if error.primary is None and origin is not None:
        error.diagnostic = replace(error.diagnostic, primary=origin)


@contextmanager
def diagnostic_source(origin: SourceOrigin | None) -> Iterator[None]:
    """Bind failures to the compiler-owned construct currently being checked."""

    try:
        yield
    except DiagnosticError as error:
        attach_diagnostic_origin(error, origin)
        raise


def bind_diagnostic_source(
    error: DiagnosticError,
    *,
    source_unit: str,
    digest: str,
    physical_source: Path,
) -> DiagnosticError:
    """Bind a source-less diagnostic to one validated indexed source.

    Parsing happens before AST source identities can be attached.  The module
    resolver is therefore the authoritative owner of this binding: it knows
    the logical unit, exact bytes and validated physical path at the same time.
    The physical path is presentation metadata and deliberately remains out of
    the stable, relocatable diagnostic JSON payload.
    """

    primary = error.primary
    if primary is not None:
        primary = SourceOrigin(
            primary.span,
            primary.construct,
            source_unit,
            digest,
        )
    return type(error)(
        str(error),
        code=error.code,
        primary=primary,
        notes=error.notes,
        fixes=error.fixes,
        machine_fixes=error.machine_fixes,
        physical_source=physical_source,
    )


def diagnostic_from_exception(
    error: BaseException,
    *,
    code: str = "ZL-ERROR-001",
) -> Diagnostic:
    """Return structured data for typed and still-legacy exceptions."""

    if isinstance(error, DiagnosticError):
        return error.diagnostic
    return Diagnostic(code, str(error))


__all__ = [
    "DIAGNOSTIC_SCHEMA",
    "Diagnostic",
    "DiagnosticEdit",
    "DiagnosticError",
    "DiagnosticFix",
    "attach_diagnostic_origin",
    "diagnostic_source",
    "bind_diagnostic_source",
    "diagnostic_from_exception",
]

"""Strict, nonsemantic metadata for an explicitly selected project export."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping
import re


class ProjectExportError(ValueError):
    """An export is incomplete, incompatible, or cannot be published safely."""


def table(value, label, *, required=(), optional=()):
    if not isinstance(value, Mapping):
        raise ProjectExportError(f"{label} must be a table")
    if set(required) - set(value) or set(value) - set(required) - set(optional):
        raise ProjectExportError(f"{label} has missing or unknown fields")
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ProjectExportError(f"{label} must be nonempty text")
    return value


def sha256(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ProjectExportError("expected an exact SHA-256")
    return value


@dataclass(frozen=True)
class ExportProfile:
    format: str
    title: str
    author: str
    description: str
    tiles: str
    physical_manifest: str | None = None
    physical_manifest_sha256: str | None = None
    pinout: tuple[tuple[str, str], ...] = ()


def parse_export_profile(manifest, profile: str) -> ExportProfile | None:
    raw = manifest.profiles.get(profile)
    if not isinstance(raw, Mapping):
        raise ProjectExportError(f"unknown project profile '{profile}'")
    if "export" not in raw:
        return None
    value = table(
        raw["export"],
        "profile export",
        required=(
            "format",
            "title",
            "author",
            "description",
            "tiles",
        ),
        optional=("physical-manifest", "physical-manifest-sha256", "pinout"),
    )
    strings = {
        key: text(value[key], key)
        for key in (
            "format",
            "title",
            "author",
            "description",
            "tiles",
        )
    }
    if strings["format"] != "tiny-tapeout":
        raise ProjectExportError("unsupported project export format")
    if strings["tiles"] not in {
        "1x1",
        "1x2",
        "2x2",
        "3x2",
        "4x2",
        "6x2",
        "8x2",
        "3x4",
        "4x4",
        "5x4",
        "6x4",
        "8x4",
    }:
        raise ProjectExportError("unsupported Tiny Tapeout tile size")
    path, digest = value.get("physical-manifest"), value.get("physical-manifest-sha256")
    if (path is None) != (digest is None):
        raise ProjectExportError("physical-manifest requires its SHA-256")
    if path is not None:
        text(path, "physical-manifest")
        sha256(digest)
    pins = value.get("pinout", {})
    if not isinstance(pins, Mapping) or any(
        not isinstance(key, str)
        or re.fullmatch(r"(?:ui|uo|uio)\[[0-7]\]", key) is None
        or not isinstance(item, str)
        or "\x00" in item
        for key, item in pins.items()
    ):
        raise ProjectExportError("pinout must use only ui/uo/uio[0..7] text entries")
    return ExportProfile(
        **strings,
        physical_manifest=path,
        physical_manifest_sha256=digest,
        pinout=tuple(sorted(pins.items())),
    )

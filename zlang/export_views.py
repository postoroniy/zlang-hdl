"""Hash-bound SRAM views and explicit instance placement for project export.

This validates a declared physical contract, not silicon behavior or signoff.
Only LEF dimensions and the named cells/pins used by the export are inspected.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import struct

from zlang.export_profile import ProjectExportError, sha256, table, text
from zlang.export_formats.ihp_cmos5l import (
    FLOORPLAN_SHA256,
    SUPPORT_COMMIT,
    SUPPORT_REPOSITORY,
)


def json_object(payload: bytes):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ProjectExportError(f"duplicate JSON key '{key}'")
            result[key] = value
        return result

    try:
        return json.loads(
            payload,
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(
                ProjectExportError("nonfinite JSON number")
            ),
        )
    except (ValueError, UnicodeError) as error:
        raise ProjectExportError(f"invalid physical JSON: {error}") from error


def read_asset(root: Path, description: dict) -> tuple[str, bytes]:
    value = table(description, "physical asset", required=("path", "sha256"))
    relative = Path(text(value["path"], "asset path"))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ProjectExportError("physical asset must stay within its declared root")
    root = root.resolve(strict=True)
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ProjectExportError("physical asset escapes its root or is not a file")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != sha256(value["sha256"]):
        raise ProjectExportError(f"stale physical asset '{relative}'")
    return relative.as_posix(), payload


def _number(value):
    import math

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ProjectExportError("physical coordinates must be finite numbers")
    return value


def _gds_cells(payload):
    cells = []
    offset = 0
    while offset < len(payload):
        if offset + 4 > len(payload):
            raise ProjectExportError("truncated GDS record")
        length, kind, dtype = struct.unpack_from(">HBB", payload, offset)
        if length < 4 or length % 2 or offset + length > len(payload):
            raise ProjectExportError("invalid GDS record length")
        if kind == 6 and dtype == 6:  # STRNAME, ASCII
            cells.append(
                payload[offset + 4 : offset + length].rstrip(b"\0").decode("ascii")
            )
        offset += length
    return cells


def _view_contract(cell, views, power):
    lef, liberty, cdl = (views[key].decode("utf-8") for key in ("lef", "lib", "cdl"))
    name = re.escape(cell)
    macro = re.search(rf"\bMACRO\s+{name}\s+(.*?)\bEND\s+{name}(?:\s|$)", lef, re.S)
    if macro is None or len(re.findall(rf"\bMACRO\s+{name}(?:\s|$)", lef)) != 1:
        raise ProjectExportError("LEF must contain the exact unique SRAM cell")
    size = re.search(r"\bSIZE\s+([0-9.]+)\s+BY\s+([0-9.]+)\s*;", macro[1])
    if size is None or min(float(size[1]), float(size[2])) <= 0:
        raise ProjectExportError("SRAM LEF has no positive dimensions")
    lef_pins = set(re.findall(r"\bPIN\s+(\S+)", macro[1]))
    if re.search(rf'\bcell\s*\(\s*"?{name}"?\s*\)', liberty) is None:
        raise ProjectExportError("Liberty does not name the declared SRAM cell")
    cdl = re.sub(r"\n\s*\+", " ", cdl)
    subckt = re.search(rf"(?im)^\s*\.subckt\s+{name}\s+([^\n]+)", cdl)
    if subckt is None or cell not in _gds_cells(views["gds"]):
        raise ProjectExportError("GDS/CDL does not name the declared SRAM cell")
    cdl_pins = set(subckt[1].split())
    supply_pins = set()
    for net, pins in table(power, "macro power", required=("VPWR", "VGND")).items():
        if (
            not isinstance(pins, list)
            or not pins
            or any(not isinstance(pin, str) for pin in pins)
        ):
            raise ProjectExportError(f"{net} requires explicit supply pins")
        if len(pins) != len(set(pins)) or supply_pins.intersection(pins):
            raise ProjectExportError("duplicate or shorted macro supply pins")
        if any(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_!]*", pin) is None for pin in pins):
            raise ProjectExportError("unsafe macro supply pin")
        supply_pins.update(pins)
    if not supply_pins <= lef_pins or not supply_pins <= cdl_pins:
        raise ProjectExportError("declared power pin is missing from LEF/CDL")
    for pin in supply_pins:
        if re.search(rf'\bpg_pin\s*\(\s*"?{re.escape(pin)}"?\s*\)', liberty) is None:
            raise ProjectExportError("declared power pin is missing from Liberty")
    lef_supplies = set()
    for pin, body in re.findall(
        r"\bPIN\s+(\S+)\s+(.*?)\bEND\s+\1(?:\s|$)", macro[1], re.S
    ):
        if re.search(r"\bUSE\s+(?:POWER|GROUND)\s*;", body):
            lef_supplies.add(pin)
    lib_supplies = set(re.findall(r'\bpg_pin\s*\(\s*"?([^"\s)]+)"?\s*\)', liberty))
    if lef_supplies != supply_pins or lib_supplies != supply_pins:
        raise ProjectExportError(
            "physical power contract must cover every LEF/Liberty supply pin"
        )
    for net, pins in power.items():
        use, pg_type = (
            ("POWER", "primary_power")
            if net == "VPWR"
            else ("GROUND", "primary_ground")
        )
        for pin in pins:
            escaped = re.escape(pin)
            lef_pin = re.search(
                rf"\bPIN\s+{escaped}\s+(.*?)\bEND\s+{escaped}(?:\s|$)", macro[1], re.S
            )
            lib_pin = re.search(
                rf'\bpg_pin\s*\(\s*"?{escaped}"?\s*\)\s*\{{([^{{}}]*)\}}', liberty, re.S
            )
            if (
                lef_pin is None
                or re.search(rf"\bUSE\s+{use}\s*;", lef_pin[1]) is None
                or lib_pin is None
                or re.search(rf"\bpg_type\s*:\s*{pg_type}\s*;", lib_pin[1]) is None
            ):
                raise ProjectExportError(
                    "macro power/ground polarity differs from its views"
                )
    pvt = {}
    for key in ("nom_process", "nom_voltage", "nom_temperature"):
        match = re.search(rf"\b{key}\s*:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*;", liberty)
        if match is None:
            raise ProjectExportError("Liberty requires explicit nominal PVT attributes")
        pvt[key] = _number(float(match[1]))
    if min(pvt["nom_process"], pvt["nom_voltage"]) <= 0:
        raise ProjectExportError("invalid Liberty process/voltage")
    return float(size[1]), float(size[2]), pvt


def prepare_physical_views(profile, project_root, pdk_root, instances):
    """Return copied views, exact macro topology and a bounded flow configuration."""
    if profile.physical_manifest is None:
        if instances:
            raise ProjectExportError(
                "mapped instances require an explicit physical-manifest"
            )
        return {}, [], {}, {"status": "not_requested"}
    if pdk_root is None:
        raise ProjectExportError("physical-manifest requires --pdk-root")
    _, payload = read_asset(
        project_root,
        {"path": profile.physical_manifest, "sha256": profile.physical_manifest_sha256},
    )
    data = table(
        json_object(payload),
        "physical manifest",
        required=("schema", "pdk", "tiles", "floorplan", "macros"),
    )
    if data["schema"] != "zlang-physical-views-v1" or data["pdk"] != "ihp-sg13cmos5l":
        raise ProjectExportError("unsupported physical manifest schema/PDK")
    if data["tiles"] != profile.tiles:
        raise ProjectExportError(
            "physical floorplan tile selection differs from export"
        )
    macros = data["macros"]
    if not isinstance(macros, dict) or set(macros) != {
        item.mapping for item in instances
    }:
        raise ProjectExportError(
            "physical macro mappings differ from selected topology"
        )
    files = {"physical-manifest.json": payload}
    _, floorplan = read_asset(Path(pdk_root), data["floorplan"])
    if hashlib.sha256(floorplan).hexdigest() != FLOORPLAN_SHA256[profile.tiles]:
        raise ProjectExportError("floorplan differs from the pinned Tiny Tapeout tile")
    files["physical/floorplan.def"] = floorplan
    def_text = floorplan.decode("utf-8")
    units = re.search(r"\bUNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;", def_text)
    area = re.search(
        r"\bDIEAREA\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*;",
        def_text,
    )
    if units is None or area is None or int(units[1]) <= 0:
        raise ProjectExportError(
            "floorplan requires rectangular DIEAREA and explicit units"
        )
    outline = [int(area[index]) / int(units[1]) for index in range(1, 5)]
    if outline[0] >= outline[2] or outline[1] >= outline[3]:
        raise ProjectExportError("invalid floorplan outline")
    expected, boxes, config_macros, pdn = [], [], {}, []
    for mapping_name, raw in sorted(macros.items()):
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", mapping_name) is None:
            raise ProjectExportError("unsafe physical mapping asset directory")
        macro = table(
            raw,
            "physical macro",
            required=(
                "cell",
                "width",
                "depth",
                "leaf-path",
                "corner",
                "views",
                "power",
                "instances",
            ),
        )
        cell = text(macro["cell"], "cell")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cell) is None:
            raise ProjectExportError("unsafe macro cell name")
        leaf = macro["leaf-path"]
        if not isinstance(leaf, str) or (
            leaf
            and re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", leaf
            )
            is None
        ):
            raise ProjectExportError("unsafe physical macro leaf-path")
        corner = text(macro["corner"], "corner")
        if re.fullmatch(r"[A-Za-z0-9_]+", corner) is None:
            raise ProjectExportError("unsafe Liberty corner")
        view_specs = table(
            macro["views"], "macro views", required=("lef", "lib", "gds", "cdl")
        )
        views = {}
        for kind, asset in view_specs.items():
            _, contents = read_asset(Path(pdk_root), asset)
            relative = f"physical/{mapping_name}/{cell}.{kind}"
            files[relative] = contents
            views[kind] = contents
        width, height, pvt = _view_contract(cell, views, macro["power"])
        voltage = re.search(r"(?:^|_)([0-9]+)p([0-9]+)V(?:_|$)", corner)
        temperature = re.search(r"(?:^|_)(m?)([0-9]+)C(?:_|$)", corner)
        if (voltage and float(voltage[1] + "." + voltage[2]) != pvt["nom_voltage"]) or (
            temperature
            and (-1 if temperature[1] else 1) * int(temperature[2])
            != pvt["nom_temperature"]
        ):
            raise ProjectExportError("corner selector differs from Liberty nominal PVT")
        selected = [item for item in instances if item.mapping == mapping_name]
        placements = macro["instances"]
        if not isinstance(placements, dict) or set(placements) != {
            item.source_path for item in selected
        }:
            raise ProjectExportError("missing or extra SRAM instance placement")
        cell_config = {"instances": {}, "lef": [], "gds": [], "lib": {}, "spice": []}
        for kind in ("lef", "gds", "cdl"):
            cell_config["spice" if kind == "cdl" else kind] = [
                f"dir::../physical/{mapping_name}/{cell}.{kind}"
            ]
        cell_config["lib"] = {corner: [f"dir::../physical/{mapping_name}/{cell}.lib"]}
        if cell in config_macros:
            raise ProjectExportError(
                "multiple mappings of one physical cell are not yet supported"
            )
        for item in selected:
            if len(item.memories) != 1 or any(
                type(macro[key]) is not int or macro[key] != item.memories[0][key]
                for key in ("width", "depth")
            ):
                raise ProjectExportError(
                    "SRAM dimensions differ from the typed memory model"
                )
            if not leaf and cell != item.physical_module:
                raise ProjectExportError(
                    "direct macro cell differs from selected mapping"
                )
            path = item.physical_path + ("." + leaf if leaf else "")
            placement = table(
                placements[item.source_path],
                "macro placement",
                required=("location", "orientation"),
            )
            point = placement["location"]
            if (
                not isinstance(point, list)
                or len(point) != 2
                or placement["orientation"] not in {"N", "FS"}
            ):
                raise ProjectExportError(
                    "placement requires x/y and supported N/FS orientation"
                )
            x, y = (_number(value) for value in point)
            box = (x, y, x + width, y + height)
            if (
                x < outline[0]
                or y < outline[1]
                or box[2] > outline[2]
                or box[3] > outline[3]
            ):
                raise ProjectExportError("SRAM placement exceeds the floorplan outline")
            if any(
                max(x, other[0]) < min(box[2], other[2])
                and max(y, other[1]) < min(box[3], other[3])
                for other in boxes
            ):
                raise ProjectExportError("SRAM placements overlap")
            boxes.append(box)
            cell_config["instances"][path] = dict(placement)
            power = macro["power"]
            for vdd in power["VPWR"]:
                for vss in power["VGND"]:
                    pdn.append(f"^{re.escape(path)}$ VPWR VGND {vdd} {vss}")
            expected.append(
                {
                    "source_path": item.source_path,
                    "physical_path": path,
                    "mapping": mapping_name,
                    "cell": cell,
                    "memory": item.memories[0],
                    "corner": corner,
                    "pvt": pvt,
                }
            )
        config_macros[cell] = cell_config
    corners = {row["corner"] for row in expected}
    if len(corners) > 1:
        raise ProjectExportError(
            "initial export requires one explicitly shared SRAM corner"
        )
    if len({tuple(sorted(row["pvt"].items())) for row in expected}) > 1:
        raise ProjectExportError("SRAM Liberty nominal PVTs differ")
    config = {
        "PDK": data["pdk"],
        **(
            {"DEFAULT_CORNER": next(iter(corners)), "STA_CORNERS": sorted(corners)}
            if corners
            else {}
        ),
        "MACROS": config_macros,
        "PDN_MACRO_CONNECTIONS": pdn,
        "DIE_AREA": outline,
        "FP_DEF_TEMPLATE": "dir::../physical/floorplan.def",
    }
    return (
        files,
        expected,
        config,
        {
            "status": "views_checked",
            "floorplan_reference": {
                "repository": SUPPORT_REPOSITORY,
                "commit": SUPPORT_COMMIT,
            },
            "pdk": data["pdk"],
            "pdn": "NOT_RUN",
            "routing": "NOT_RUN",
        },
    )

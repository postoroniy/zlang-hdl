"""Tiny Tapeout Python wrapper over public compilation and mapping products.

The wrapper emits project files. It never changes language semantics, inserts
CDC/reset logic, runs project Python, or claims physical/hardware acceptance.
"""

from __future__ import annotations

from decimal import Decimal
import json
import re

from zlang.export_hdl import validate_export_hdl
from zlang.export_profile import ProjectExportError
from zlang.export_topology import mapped_instances
from zlang.export_views import prepare_physical_views
from zlang.ir.cdc import ResetMode, ResetPolarity
from zlang.ir.top_abi import build_top_physical_abi
from zlang.platform_constraints import (
    ConstraintFormat,
    build_constraint_artifact,
    parse_platform_profile,
)


TEMPLATE_REPOSITORY = "https://github.com/TinyTapeout/ttihp-verilog-template"
TEMPLATE_COMMIT = "3b87b05b738e62103995470f655c4d218d6407fb"
PIN_NAMES = tuple(
    f"{group}[{bit}]" for group in ("ui", "uo", "uio") for bit in range(8)
)


def _validate_abi(module):
    if re.fullmatch(r"tt_um_[A-Za-z0-9_]+", module.name) is None:
        raise ProjectExportError("Tiny Tapeout top must have a unique tt_um_ name")
    leaves = build_top_physical_abi(module).leaves
    actual = {leaf.external_name: (leaf.direction.value, leaf.width) for leaf in leaves}
    expected = {
        "clk": ("input", 1),
        "rst_n": ("input", 1),
        "ena": ("input", 1),
        "ui_in": ("input", 8),
        "uo_out": ("output", 8),
        "uio_in": ("input", 8),
        "uio_out": ("output", 8),
        "uio_oe": ("output", 8),
    }
    if (
        len(actual) != len(leaves)
        or actual != expected
        or any(leaf.array_dimensions for leaf in leaves)
    ):
        raise ProjectExportError("top ports differ from the Tiny Tapeout physical ABI")
    if len(module.clock_domains) != 1:
        raise ProjectExportError(
            "initial Tiny Tapeout export requires exactly one clock domain"
        )
    domain = module.clock_domains[0]
    if (domain.clock, domain.reset) != (
        "clk",
        "rst_n",
    ) or domain.reset_polarity is not ResetPolarity.ACTIVE_LOW:
        raise ProjectExportError("Tiny Tapeout requires clk and active-low rst_n")
    if domain.reset_mode is not ResetMode.ASYNCHRONOUS:
        raise ProjectExportError(
            "initial Tiny Tapeout export requires asynchronous rst_n"
        )


def prepare_project(
    *, result, artifact, workspace, profile_name, profile, mappings, pdk_root
):
    """Prepare actual TT files from an already selected, emitted public product."""
    graph = result.implementation_graph
    if (
        graph is not None
        and not graph.is_generic
        and graph.architecture_template_identity
        not in {
            "project.mapped_modules.v1",
            "project.mapped_memory.v1",
        }
    ):
        raise ProjectExportError(
            "Tiny Tapeout export requires generic RTL or project-defined mappings"
        )
    _validate_abi(result.ir)
    validate_export_hdl(artifact.text)
    clocks = parse_platform_profile(workspace.manifest, profile_name)
    if clocks is None or len(clocks.clocks) != 1:
        raise ProjectExportError("export requires one explicit platform clock period")
    constraint = build_constraint_artifact(
        result.ir, artifact, clocks.clocks[0], ConstraintFormat.SDC
    )
    period = constraint.period_ns
    frequency = Decimal(1_000_000_000) / period
    # info.yaml requires integer Hz. Never silently round its frequency away
    # from the SDC/flow period, which is owned by the selected platform table.
    if frequency != frequency.to_integral_value():
        raise ProjectExportError(
            "clock period must describe an exact integer frequency in Hz"
        )
    raw_names = workspace.manifest.profiles[profile_name].get("external-mappings", ())
    specs = tuple(
        item for item in workspace.manifest.external_mappings if item.name in raw_names
    )
    inventory = mapped_instances(result.ir, artifact, mappings, specs)
    physical_files, expected, physical_config, physical = prepare_physical_views(
        profile,
        workspace.manifest.project_root,
        pdk_root,
        inventory,
    )
    files = {
        "src/project.sv": artifact.text.encode(),
        "src/timing.sdc": constraint.text.encode(),
        "backend-artifact.json": artifact.to_json().encode(),
        **physical_files,
    }
    if artifact.companions:
        raise ProjectExportError(
            "ROM companion publication is not yet qualified for Tiny Tapeout"
        )
    info = {
        "project": {
            "title": profile.title,
            "author": profile.author,
            "description": profile.description,
            "language": "SystemVerilog",
            "clock_hz": int(frequency),
            "tiles": profile.tiles,
            "top_module": artifact.module,
            "source_files": ["project.sv"],
        },
        "pinout": {pin: dict(profile.pinout).get(pin, "") for pin in PIN_NAMES},
        "yaml_version": 6,
    }
    # JSON is a YAML 1.2 subset; no runtime PyYAML dependency is needed.
    files["info.yaml"] = (json.dumps(info, indent=2, ensure_ascii=True) + "\n").encode()
    config = {
        "PDK": "ihp-sg13cmos5l",
        "CLOCK_PORT": "clk",
        "CLOCK_PERIOD": float(period),
        "PNR_SDC_FILE": "dir::timing.sdc",
        "SIGNOFF_SDC_FILE": "dir::timing.sdc",
        "RUN_LINTER": True,
        "LINTER_INCLUDE_PDK_MODELS": True,
        **physical_config,
    }
    files["src/config.json"] = (
        json.dumps(config, indent=2, sort_keys=True) + "\n"
    ).encode()
    files["docs/info.md"] = (
        f"# {profile.title}\n\n{profile.description}\n\n"
        "## How to test\n\nUse the source project's independent testbench before submission.\n\n"
        "## External hardware\n\nThe pinout is declared in info.yaml.\n"
    ).encode()
    files["README.md"] = (
        f"# {profile.title}\n\n{profile.description}\n\n"
        "Generated by the ZLang Tiny Tapeout Python wrapper. This directory is a prepared\n"
        "project, not a routed or signoff-qualified design. Review the receipt and use\n"
        "the selected shuttle's official flow and precheck before submission. No hosted\n"
        "workflow, programming operation or publication is run by export.\n\n"
        f"Template ABI reference: {TEMPLATE_REPOSITORY}/tree/{TEMPLATE_COMMIT}\n\n"
        "SRAM views and placement, when present, are hash-bound. PDN connectivity,\n"
        "routing, DRC/LVS and silicon behavior require their own physical checks.\n"
    ).encode()
    receipt = {
        "format": "tiny-tapeout",
        "wrapper": "zlang.export_formats.tiny_tapeout",
        "template": {"repository": TEMPLATE_REPOSITORY, "commit": TEMPLATE_COMMIT},
        "top": artifact.module,
        "tiles": profile.tiles,
        "clock": constraint.identity_data(),
        "mapped_instances": [item.to_data() for item in inventory],
        "expected_macros": expected,
        "physical": physical,
        "physical_equivalence": "UNVERIFIED",
        "routing": "NOT_RUN",
        "signoff": "NOT_RUN",
        "hardware": "NOT_RUN",
    }
    return files, receipt

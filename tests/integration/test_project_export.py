"""Public synthetic controls for Python project export, not foundry qualification."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys

import pytest

from zlang.backend.systemverilog import emit_artifact
from zlang.compiler import compile_file
from zlang.export_formats.tiny_tapeout import prepare_project
from zlang.export_profile import ProjectExportError, parse_export_profile
from zlang.export_topology import validate_synthesis_topology
from zlang.project_export import export_project
from zlang.workspace import load_project_workspace, update_project_lock


TOP = """module tt_um_counter {
 clock clk
 async reset rst_n @clk { polarity active_low release externally_synchronized }
 in ena:bit
 in ui_in,uio_in:u8
 out uo_out,uio_out,uio_oe:u8
 reg count:u8=0
 when ena { count <- truncate<8>(count + 1) }
 uo_out=count uio_out=ui_in ^ uio_in uio_oe=0
}"""
PROFILE = """schema=1
[project]
name="example.export"
version="1"
source-root="src"
[profiles.asic]
[profiles.asic.platform.clocks.clk]
period-ns=20.0
[profiles.asic.export]
format="tiny-tapeout"
title="Portable counter"
author="Example author"
description="Independent synthetic export example"
tiles="2x2"
"""
RAM = """interface RamPins {
 clock clk
 async reset rst_n @clk { polarity active_low release externally_synchronized }
 in re,we:bit in a:u3 in d:u8 out q:u8
 timing { latency 1 ii 1 }
}
module RamModel:RamPins {
 memory cells:mem<u8,8> @clk {
  read_write_port p init 0 read_latency 1 collision old
  reset { contents preserve read_data clear }
 }
 cells.p.read_enable=re cells.p.write_enable=we cells.p.address=a cells.p.write_data=d
 q=cells.p.read_data
}
extern module Ram:RamPins { model RamModel }
"""
MACRO = """module ExampleRam(input clk,rst_n,re,we,input [2:0] a,input [7:0] d,output reg [7:0] q);
reg [7:0] cells[0:7];integer i;initial for(i=0;i<8;i=i+1)cells[i]=0;
always @(posedge clk or negedge rst_n) begin
if(!rst_n)q<=0;else begin if(re)q<=cells[a];if(we)cells[a]<=d;end end
endmodule
"""
MAPPING = """
[external-mappings.ram]
logical-module="Ram"
backend="systemverilog"
physical-module="ExampleRam"
memory-collision="old"
sources=["rtl/ram.sv"]
[external-mappings.ram.ports]
clk="clk"
rst_n="rst_n"
re="re"
we="we"
a="a"
d="d"
q="q"
"""


def _project(root, *, banks=0):
    root.mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir()
    source = root / "src/top.zhl"
    project = root / "zlang.toml"
    source.write_text(TOP)
    project.write_text(PROFILE)
    if banks:
        (root / "rtl").mkdir()
        (root / "rtl/ram.sv").write_text(MACRO)
        children = "\n".join(
            f"bank{i}:Ram {{ re=ena we=ena & ui_in[7] a=bitcast<u3>(ui_in[2:0]) d=uio_in }}"
            for i in range(banks)
        )
        source.write_text(
            RAM
            + TOP.replace(
                "reg count:u8=0\n when ena { count <- truncate<8>(count + 1) }",
                children,
            ).replace(
                "uo_out=count",
                "uo_out=" + " ^ ".join(f"bank{i}.q" for i in range(banks)),
            )
        )
        project.write_text(
            PROFILE.replace(
                "[profiles.asic]\n", '[profiles.asic]\nexternal-mappings=["ram"]\n'
            )
            + MAPPING
        )
    (root / "LICENSE").write_text("Synthetic fixture license text\n")
    update_project_lock(project)
    return source, project


def _physical(root, project, banks):
    pdk = root / "pdk"
    pdk.mkdir()
    cell = "ExampleRam"

    def record(kind, dtype, contents=b""):
        if len(contents) % 2:
            contents += b"\0"
        return struct.pack(">HBB", len(contents) + 4, kind, dtype) + contents

    payloads = {
        "lef": f"MACRO {cell}\n SIZE 10 BY 20 ;\n PIN VDD!\n USE POWER ;\n END VDD!\n PIN VSS!\n USE GROUND ;\n END VSS!\nEND {cell}\n".encode(),
        "lib": f'library(example) {{ nom_voltage:1.2; nom_temperature:25; nom_process:1; cell({cell}) {{ pg_pin("VDD!") {{ pg_type:primary_power; }} pg_pin("VSS!") {{ pg_type:primary_ground; }} }} }}'.encode(),
        "cdl": f".SUBCKT {cell} clk rst_n re we a d q VDD! VSS!\n.ENDS {cell}\n".encode(),
        "gds": record(0, 2, struct.pack(">H", 600))
        + record(5, 2, b"\0" * 24)
        + record(6, 6, cell.encode())
        + record(7, 0)
        + record(4, 0),
    }
    views = {}
    for kind, payload in payloads.items():
        (pdk / f"ram.{kind}").write_bytes(payload)
        views[kind] = {
            "path": f"ram.{kind}",
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    floorplan = (
        Path(__file__).parents[1] / "fixtures/tiny_tapeout/tt_block_2x2_pgvdd.def"
    ).read_bytes()
    (pdk / "floorplan.def").write_bytes(floorplan)
    descriptor = {
        "schema": "zlang-physical-views-v1",
        "pdk": "ihp-sg13cmos5l",
        "tiles": "2x2",
        "floorplan": {
            "path": "floorplan.def",
            "sha256": hashlib.sha256(floorplan).hexdigest(),
        },
        "macros": {
            "ram": {
                "cell": cell,
                "width": 8,
                "depth": 8,
                "leaf-path": "",
                "corner": "nom_typ_1p20V_25C",
                "views": views,
                "power": {"VPWR": ["VDD!"], "VGND": ["VSS!"]},
                "instances": {
                    f"bank{i}": {"location": [i * 15 + 1, 1], "orientation": "N"}
                    for i in range(banks)
                },
            }
        },
    }
    _write_descriptor(root, project, descriptor)
    return pdk, descriptor


def _write_descriptor(root, project, descriptor):
    payload = json.dumps(descriptor, sort_keys=True).encode()
    (root / "physical.json").write_bytes(payload)
    value = project.read_text()
    import re

    value = re.sub(r"^physical-manifest(?:-sha256)?=.*\n", "", value, flags=re.M)
    value = value.replace(
        'tiles="2x2"',
        'tiles="2x2"\nphysical-manifest="physical.json"\n'
        f'physical-manifest-sha256="{hashlib.sha256(payload).hexdigest()}"',
    )
    project.write_text(value)
    update_project_lock(project)


def test_real_python_wrapper_matches_cli_and_preserves_compilation(tmp_path):
    source, project = _project(tmp_path / "project")
    before = compile_file(source, project=project, top="tt_um_counter")
    result = compile_file(source, project=project, profile="asic", top="tt_um_counter")
    a = emit_artifact(before.ir, selected_ir_identity=before.selected_ir_identity)
    b = emit_artifact(result.ir, selected_ir_identity=result.selected_ir_identity)
    assert (
        a.text == b.text and before.selected_ir_identity == result.selected_ir_identity
    )
    ws = load_project_workspace(source, project=project)
    files, metadata = prepare_project(
        result=result,
        artifact=b,
        workspace=ws,
        profile_name="asic",
        profile=parse_export_profile(ws.manifest, "asic"),
        mappings=(),
        pdk_root=None,
    )
    out = tmp_path / "cli"
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "zlang.cli",
            "export",
            str(source),
            "--format",
            "tiny-tapeout",
            "--project",
            str(project),
            "--profile",
            "asic",
            "--output",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert process.returncode == 0, process.stderr
    for name, payload in files.items():
        assert (out / name).read_bytes() == payload
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["mapped_instances"] == [] == receipt["expected_macros"]
    assert receipt["template"] == metadata["template"]
    assert receipt["state"] == "prepared" and receipt["synthesis"] == "NOT_RUN"
    info = json.loads((out / "info.yaml").read_text())
    assert info["project"]["clock_hz"] == 50_000_000 and len(info["pinout"]) == 24


@pytest.mark.parametrize("banks", [1, 2, 3, 5])
def test_sram_inventory_counts_instances_not_source_definitions(tmp_path, banks):
    source, project = _project(tmp_path, banks=banks)
    pdk, _ = _physical(tmp_path, project, banks)
    receipt = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=tmp_path / "out"
    )
    assert len(receipt["expected_macros"]) == banks
    assert {item["physical_path"] for item in receipt["expected_macros"]} == {
        f"bank{i}.external_impl" for i in range(banks)
    }
    assert all(
        item["memories"][0]["width"] == 8 for item in receipt["mapped_instances"]
    )
    assert receipt["physical_equivalence"] == "UNVERIFIED"
    out2 = tmp_path / "out2"
    second = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=out2
    )
    assert receipt == second


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "extra",
        "width",
        "depth",
        "cell",
        "supply",
        "polarity",
        "missing_supply",
        "pvt",
        "floorplan",
        "overlap",
        "outside",
        "orientation",
        "corner",
        "hash",
        "escape",
    ],
)
def test_sram_topology_and_views_fail_closed(tmp_path, fault):
    source, project = _project(tmp_path, banks=2)
    pdk, descriptor = _physical(tmp_path, project, 2)
    macro = descriptor["macros"]["ram"]
    if fault == "missing":
        del macro["instances"]["bank1"]
    elif fault == "extra":
        macro["instances"]["bank2"] = {"location": [60, 1], "orientation": "N"}
    elif fault in {"width", "depth"}:
        macro[fault] *= 2
    elif fault == "cell":
        macro["cell"] = "MissingCell"
    elif fault == "supply":
        macro["power"]["VPWR"] = ["WRONG"]
    elif fault == "missing_supply":
        edits = {
            "lef": (
                "END ExampleRam",
                "PIN VDDARRAY!\n USE POWER ;\n END VDDARRAY!\nEND ExampleRam",
            ),
            "lib": (
                'pg_pin("VSS!")',
                'pg_pin("VDDARRAY!") { pg_type:primary_power; } pg_pin("VSS!")',
            ),
            "cdl": ("VDD! VSS!", "VDD! VDDARRAY! VSS!"),
        }
        for kind, (old, new) in edits.items():
            asset = macro["views"][kind]
            path = pdk / asset["path"]
            path.write_text(path.read_text().replace(old, new))
            asset["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif fault == "polarity":
        macro["power"]["VPWR"], macro["power"]["VGND"] = (
            macro["power"]["VGND"],
            macro["power"]["VPWR"],
        )
    elif fault == "pvt":
        path = pdk / macro["views"]["lib"]["path"]
        path.write_text(path.read_text().replace("nom_voltage:1.2", "nom_voltage:1.08"))
        macro["views"]["lib"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif fault == "floorplan":
        path = pdk / descriptor["floorplan"]["path"]
        path.write_text(path.read_text().replace("419520", "200000"))
        descriptor["floorplan"]["sha256"] = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    elif fault == "overlap":
        macro["instances"]["bank1"]["location"] = [1, 1]
    elif fault == "outside":
        macro["instances"]["bank1"]["location"] = [9999, 1]
    elif fault == "orientation":
        macro["instances"]["bank1"]["orientation"] = "E"
    elif fault == "corner":
        macro["corner"] = "bad*corner"
    elif fault == "hash":
        macro["views"]["lef"]["sha256"] = "0" * 64
    elif fault == "escape":
        macro["views"]["lef"]["path"] = "../outside.lef"
    _write_descriptor(tmp_path, project, descriptor)
    with pytest.raises(ProjectExportError):
        export_project(
            source,
            project=project,
            profile="asic",
            pdk_root=pdk,
            output=tmp_path / "out",
        )
    receipt = json.loads((tmp_path / "out/receipt.json").read_text())
    assert receipt["state"] == "failed" and receipt["synthesis"] == "NOT_RUN"
    assert not (tmp_path / "out/info.yaml").exists()


def test_stale_manifest_and_missing_physical_contract_are_not_success(tmp_path):
    source, project = _project(tmp_path, banks=1)
    with pytest.raises(ProjectExportError, match="physical-manifest"):
        export_project(
            source, project=project, profile="asic", output=tmp_path / "missing"
        )
    pdk, _ = _physical(tmp_path, project, 1)
    (tmp_path / "physical.json").write_text("{}")
    with pytest.raises(ProjectExportError, match="stale"):
        export_project(
            source,
            project=project,
            profile="asic",
            pdk_root=pdk,
            output=tmp_path / "stale",
        )


@pytest.mark.parametrize("fault", ["top", "width", "direction", "reset"])
def test_tt_abi_validation(tmp_path, fault):
    source, project = _project(tmp_path)
    value = source.read_text()
    if fault == "top":
        value = value.replace("tt_um_counter", "OrdinaryTop")
    elif fault == "width":
        value = value.replace(
            "out uo_out,uio_out,uio_oe:u8", "out uo_out,uio_out:u8 out uio_oe:u7"
        )
    elif fault == "direction":
        value = value.replace("in ena:bit", "out ena:bit ena=1").replace(
            "when ena", "when ui_in[0]"
        )
    elif fault == "reset":
        value = value.replace("active_low", "active_high")
    source.write_text(value)
    with pytest.raises(ProjectExportError):
        export_project(source, project=project, profile="asic", output=tmp_path / "out")


def test_export_never_overwrites_or_follows_output_symlinks(tmp_path):
    source, project = _project(tmp_path / "project")
    out = tmp_path / "out"
    export_project(source, project=project, profile="asic", output=out)
    receipt = (out / "receipt.json").read_bytes()
    with pytest.raises(ProjectExportError, match="fresh"):
        export_project(source, project=project, profile="asic", output=out)
    assert (out / "receipt.json").read_bytes() == receipt
    (tmp_path / "link").symlink_to(out, target_is_directory=True)
    with pytest.raises(ProjectExportError, match="symlink"):
        export_project(
            source, project=project, profile="asic", output=tmp_path / "link/new"
        )


@pytest.mark.parametrize("fault", ["lost", "extra", "replace", "opaque", "recursive"])
def test_actual_cell_graph_controls(fault):
    expected = [{"physical_path": "bank.external_impl", "cell": "ExampleRam"}]
    netlist = {
        "modules": {
            "Top": {"cells": {"bank": {"type": "Wrapper"}}},
            "Wrapper": {"cells": {"external_impl": {"type": "ExampleRam"}}},
        }
    }
    assert validate_synthesis_topology(netlist, "Top", expected)["count"] == 1
    cells = netlist["modules"]["Wrapper"]["cells"]
    if fault == "lost":
        cells.clear()
    elif fault == "extra":
        cells["other"] = {"type": "ExampleRam"}
    elif fault == "replace":
        cells["external_impl"]["type"] = "$mem_v2"
    elif fault == "opaque":
        cells["external_impl"]["type"] = "Undeclared"
    elif fault == "recursive":
        cells["other"] = {"type": "Top"}
    with pytest.raises(ProjectExportError):
        validate_synthesis_topology(netlist, "Top", expected)


@pytest.mark.parametrize("shape", ["hierarchy", "array_names"])
def test_nested_and_array_mapping_paths_use_the_shared_allocator(tmp_path, shape):
    source, project = _project(tmp_path, banks=1)
    pdk, descriptor = _physical(tmp_path, project, 1)
    raw = source.read_text()
    placement = descriptor["macros"]["ram"]["instances"].pop("bank0")
    if shape == "hierarchy":
        container = """module Container {
 clock clk
 async reset rst_n @clk { polarity active_low release externally_synchronized }
 in re,we:bit in a:u3 in d:u8 out q:u8
 r:Ram { re we a d } q=r.q
}
"""
        raw = raw.replace(
            "module tt_um_counter", container + "module tt_um_counter"
        ).replace("bank0:Ram", "bank0:Container")
        descriptor["macros"]["ram"]["instances"]["bank0.r"] = placement
    else:
        binding = (
            "bank0:Ram { re=ena we=ena & ui_in[7] a=bitcast<u3>(ui_in[2:0]) d=uio_in }"
        )
        raw = raw.replace(
            binding,
            """bank[1]:Ram
 bank_0:Ram { re=ena we=ena & ui_in[7] a=bitcast<u3>(ui_in[2:0]) d=ui_in }
 generate(i in 0..1) {
  bank[i].re=ena bank[i].we=ena & ui_in[7]
  bank[i].a=bitcast<u3>(ui_in[2:0]) bank[i].d=uio_in
 }
""",
        ).replace("uo_out=bank0.q", "uo_out=bank[0].q ^ bank_0.q")
        descriptor["macros"]["ram"]["instances"] = {
            "bank[0]": placement,
            "bank_0": {"location": [20, 1], "orientation": "N"},
        }
    source.write_text(raw)
    _write_descriptor(tmp_path, project, descriptor)
    receipt = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=tmp_path / "out"
    )
    rows = receipt["expected_macros"]
    assert {row["source_path"] for row in rows} == set(
        descriptor["macros"]["ram"]["instances"]
    )
    assert len({row["physical_path"] for row in rows}) == len(rows)
    if shape == "hierarchy":
        assert rows[0]["physical_path"] == "bank0.r.external_impl"
    else:
        assert {row["physical_path"] for row in rows} != {"bank_0.external_impl"}


def test_source_change_during_preparation_is_rejected(tmp_path, monkeypatch):
    source, project = _project(tmp_path)
    import zlang.export_formats.tiny_tapeout as wrapper

    original = wrapper.prepare_project

    def change(**kwargs):
        products = original(**kwargs)
        source.write_text(source.read_text() + "\n// changed input\n")
        return products

    monkeypatch.setattr(wrapper, "prepare_project", change)
    with pytest.raises(ProjectExportError, match="changed during export"):
        export_project(source, project=project, profile="asic", output=tmp_path / "out")
    assert json.loads((tmp_path / "out/receipt.json").read_text())["state"] == "failed"
    assert not (tmp_path / "out/src/project.sv").exists()


def test_synthesis_timeout_keeps_deadline_logs_and_terminal_receipt(
    tmp_path, monkeypatch
):
    source, project = _project(tmp_path)
    import zlang.export_synthesis as stage

    class Tools:
        def executable(self, name):
            return Path("/non-executed") / name

        def environment(self, output):
            return {}

    monkeypatch.setattr(stage, "load_toolchain", lambda path: Tools())
    (tmp_path / "fixture-manifest").write_text("{}")

    def timeout(argv, **kwargs):
        assert kwargs["timeout"] == 30
        raise subprocess.TimeoutExpired(
            argv, 30, output=b"partial stdout", stderr=b"partial stderr"
        )

    monkeypatch.setattr(stage, "run_bounded_process", timeout)
    out = tmp_path / "out"
    with pytest.raises(ProjectExportError, match="synthesis did not complete"):
        export_project(
            source,
            project=project,
            profile="asic",
            output=out,
            toolchain_manifest=tmp_path / "fixture-manifest",
        )
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["state"] == "failed"
    assert receipt["synthesis"] == receipt["stages"][0]["state"] == "timeout"
    assert (out / "synthesis.stdout.log").read_text() == "partial stdout"
    assert (out / "synthesis.stderr.log").read_text() == "partial stderr"


def test_missing_toolchain_is_unavailable_not_a_prepared_success(tmp_path):
    source, project = _project(tmp_path)
    out = tmp_path / "out"
    with pytest.raises(FileNotFoundError):
        export_project(
            source,
            project=project,
            profile="asic",
            output=out,
            toolchain_manifest=tmp_path / "missing-toolchain",
        )
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["state"] == "unavailable" and receipt["synthesis"] == "UNAVAILABLE"


def test_literal_dot_in_verilog_instance_is_not_a_hierarchy_separator():
    expected = [{"physical_path": "bank.storage.ram", "cell": "Macro"}]
    literal = {
        "modules": {
            "Top": {"cells": {"bank": {"type": "Wrapper"}}},
            "Wrapper": {"cells": {"storage.ram": {"type": "Macro"}}},
        }
    }
    with pytest.raises(ProjectExportError, match="topology"):
        validate_synthesis_topology(literal, "Top", expected)
    nested = {
        "modules": {
            "Top": {"cells": {"bank": {"type": "Wrapper"}}},
            "Wrapper": {"cells": {"storage": {"type": "Inner"}}},
            "Inner": {"cells": {"ram": {"type": "Macro"}}},
        }
    }
    assert validate_synthesis_topology(nested, "Top", expected)["count"] == 1


@pytest.mark.parametrize(
    "dependency", ["include", "readmem", "macro_readmem", "inactive", "paste"]
)
def test_export_refuses_unbound_hdl_dependencies_before_publication(
    tmp_path, dependency
):
    source, project = _project(tmp_path, banks=1)
    pdk, _ = _physical(tmp_path, project, 1)
    external = tmp_path / "unlocked.svh"
    external.write_text("// untracked dependency\n")
    prefix = {
        "include": f'`include "{external}"\n',
        "readmem": "",
        "macro_readmem": "`define LOAD_MEM $readmemh\n",
        "inactive": f'`ifdef NOT_DEFINED\n`include "{external}"\n`endif\n',
        "paste": "`define JOIN(a,b) a``b\n",
    }[dependency]
    rtl = MACRO
    if dependency in {"readmem", "macro_readmem"}:
        operation = "$readmemh" if dependency == "readmem" else "`LOAD_MEM"
        rtl = rtl.replace(
            "integer i;", f'integer i; initial {operation}("{external}",cells);'
        )
    (tmp_path / "rtl/ram.sv").write_text(prefix + rtl)
    update_project_lock(project)
    for attempt in (1, 2):
        external.write_text(f"// changed dependency {attempt}\n")
        output = tmp_path / f"out{attempt}"
        with pytest.raises(ProjectExportError, match="self-contained HDL"):
            export_project(
                source, project=project, profile="asic", pdk_root=pdk, output=output
            )
        receipt = json.loads((output / "receipt.json").read_text())
        assert receipt["state"] == "failed" and receipt["synthesis"] == "NOT_RUN"
        assert not (output / "info.yaml").exists()
        assert not (output / "src/project.sv").exists()


def test_hdl_dependency_guard_preserves_nonexecutable_text_and_local_macros(tmp_path):
    from zlang.export_hdl import validate_export_hdl

    validate_export_hdl(r"""
// `include "missing.svh" and $readmemh("file", words)
/* $fopen("file"); `include "unused" */
localparam MESSAGE = "quoted \" `include $readmemh";
wire \$readmemh ;
wire ordinary$readmemh;
`define VALUE d
`ifdef VALUE
assign q=`VALUE;
`endif
""")
    source, project = _project(tmp_path, banks=1)
    pdk, _ = _physical(tmp_path, project, 1)
    (tmp_path / "rtl/ram.sv").write_text(
        '// `include "absent"; $readmemh("absent",cells)\n'
        + "`define WRITE_DATA d\n"
        + MACRO.replace("cells[a]<=d", "cells[a]<=`WRITE_DATA")
    )
    update_project_lock(project)
    receipt = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=tmp_path / "out"
    )
    assert receipt["state"] == "prepared"


@pytest.mark.parametrize(
    "variant",
    [
        "borrowed",
        "unrelated",
        "duplicate_cell",
        "duplicate_pin",
        "owning_library",
        "nested_pvt",
        "duplicate_pvt",
        "comments",
    ],
)
def test_liberty_power_is_scoped_to_unique_cell_and_owning_library(tmp_path, variant):
    source, project = _project(tmp_path, banks=1)
    pdk, descriptor = _physical(tmp_path, project, 1)
    lib = pdk / "ram.lib"
    value = lib.read_text()
    if variant == "borrowed":
        value = value.replace(
            "cell(ExampleRam) {", "cell(ExampleRam) { } cell(Unrelated) {"
        )
    elif variant == "unrelated":
        value = (
            value[:-1]
            + ' cell(Unrelated) { pg_pin("AUX!") { pg_type:primary_power; } } }'
        )
    elif variant == "duplicate_cell":
        value = value[:-1] + " cell(ExampleRam) {} }"
    elif variant == "duplicate_pin":
        value = value.replace(
            'pg_pin("VDD!")', 'pg_pin("VDD!") { pg_type:primary_power; } pg_pin("VDD!")'
        )
    elif variant == "owning_library":
        value = (
            "library(unrelated) { nom_voltage:9; nom_process:2; nom_temperature:99; }\n"
            + value
        )
    elif variant == "nested_pvt":
        value = value.replace("nom_voltage:1.2;", "").replace(
            "cell(ExampleRam) {", "cell(ExampleRam) { nom_voltage:1.2;"
        )
    elif variant == "duplicate_pvt":
        value = value.replace("nom_voltage:1.2;", "nom_voltage:1.2; nom_voltage:1.2;")
    else:
        value = value.replace(
            "nom_voltage:1.2;", "nom_voltage:1.2/*comment*/;"
        ).replace(
            "cell(ExampleRam) {",
            '/* cell(ExampleRam) {} */ cell("ExampleRam") { note:"brace } and \\"quote\\"";',
        )
    lib.write_text(value)
    descriptor["macros"]["ram"]["views"]["lib"]["sha256"] = hashlib.sha256(
        lib.read_bytes()
    ).hexdigest()
    _write_descriptor(tmp_path, project, descriptor)
    output = tmp_path / "out"
    if variant in {"unrelated", "owning_library", "comments"}:
        receipt = export_project(
            source, project=project, profile="asic", pdk_root=pdk, output=output
        )
        assert receipt["state"] == "prepared"
        assert receipt["expected_macros"][0]["pvt"]["nom_voltage"] == 1.2
    else:
        with pytest.raises(ProjectExportError, match="Liberty"):
            export_project(
                source, project=project, profile="asic", pdk_root=pdk, output=output
            )
        assert json.loads((output / "receipt.json").read_text())["state"] == "failed"


@pytest.mark.parametrize("failure", ["missing", "permission"])
def test_synthesis_launch_error_has_terminal_status_and_logs(
    tmp_path, monkeypatch, failure
):
    source, project = _project(tmp_path)
    import zlang.export_synthesis as stage

    executable = tmp_path / "unavailable-executable"
    if failure == "permission":
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o644)

    class Tools:
        def executable(self, name):
            return executable

        def environment(self, output):
            return {}

    monkeypatch.setattr(stage, "load_toolchain", lambda path: Tools())
    manifest = tmp_path / "fixture-toolchain.json"
    manifest.write_text("{}")
    output = tmp_path / "out"
    error = FileNotFoundError if failure == "missing" else PermissionError
    with pytest.raises(error):
        export_project(
            source,
            project=project,
            profile="asic",
            output=output,
            toolchain_manifest=manifest,
        )
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["state"] == ("unavailable" if failure == "missing" else "failed")
    assert receipt["synthesis"] == ("UNAVAILABLE" if failure == "missing" else "ERROR")
    assert receipt["stages"][0]["state"] == "error"
    assert receipt["stages"][0]["timeout_seconds"] == 30
    assert (output / "synthesis.stdout.log").is_file()
    assert (output / "synthesis.stderr.log").read_text()


TRUSTED_WRAPPER = """
from pathlib import Path
ZLANG_EXPORT_API = 1
Path(__file__).with_suffix(".loaded").touch()

def export(*, ir, artifact, project, profile, output, argv, wrapper_sha256):
    assert ir.name == artifact.module == "tt_um_counter"
    assert profile == "asic" and project.name == "zlang.toml"
    output.mkdir()
    (output / "top.sv").write_bytes(artifact.text.encode())
    (output / "receipt.json").write_text(wrapper_sha256)
    (output / "arguments").write_text(repr(argv))
"""


def _compile_action(root, banks=0):
    source, project = _project(root, banks=banks)
    wrapper = root / "wrappers" / "demo.py"
    wrapper.parent.mkdir()
    wrapper.write_text(TRUSTED_WRAPPER)
    output = root / "build" / "example"
    args = [str(source), "--project", str(project), "--profile", "asic", "--top", "tt_um_counter"]
    action = ["--export", "wrappers/demo.py", "--output", str(output)]
    return args, action, wrapper, output


@pytest.mark.parametrize("banks", [0, 2])
def test_compile_wrapper_exact_single_emission(tmp_path, banks):
    from zlang.cli import main
    from zlang import cli_command
    from unittest.mock import patch

    args, action, wrapper, output = _compile_action(tmp_path, banks)
    direct = tmp_path / "direct.sv"
    assert main(args + ["--systemverilog", str(direct)]) == 0
    assert not wrapper.with_suffix(".loaded").exists()
    digest = hashlib.sha256(wrapper.read_bytes()).hexdigest()
    tail = ["--export", "--help", "with space", "--", "--profile"]
    with patch.object(cli_command.sv_backend, "emit_artifact", wraps=emit_artifact) as emit:
        assert main(args + action + ["--wrapper-sha256", digest, "--", *tail]) == 0
        assert emit.call_count == 1
    assert (output / "top.sv").read_bytes() == direct.read_bytes()
    assert (output / "arguments").read_text() == repr(tail)
    assert (output / "receipt.json").read_text() == digest
    receipt = json.loads((output / "zlang-export.json").read_bytes())
    assert receipt["wrapper_sha256"] == digest
    assert receipt["rtl_sha256"] == hashlib.sha256(direct.read_bytes()).hexdigest()
    assert receipt["files"]["top.sv"] == receipt["rtl_sha256"]
    assert receipt["selected_ir_identity"]
    assert {"zlang.toml", "zlang.lock", "src/top.zhl"} <= receipt["inputs"].keys()
    if banks:
        assert "ExampleRam" in direct.read_text()
        assert "rtl/ram.sv" in receipt["inputs"]


def test_compile_wrapper_requires_explicit_unambiguous_request(tmp_path):
    from zlang.cli import main

    args, action, wrapper, output = _compile_action(tmp_path)
    wrapper.with_name("alias.py").symlink_to(wrapper)
    output.parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(SystemExit) as error:
        main(args + action)
    assert error.value.code == 2
    output.parent.unlink()
    for invalid in (
        action + action[:2], action + ["--expor", action[1]], ["--expor", *action[1:]],
        action + ["--check"], action + ["--wrapper-sha256", "a" * 64],
        ["--export", "wrappers/alias.py", *action[2:]],
        ["--export", str(wrapper), *action[2:]], action[2:],
    ):
        with pytest.raises(SystemExit) as error:
            main(args + invalid)
        assert error.value.code == 2
    assert not wrapper.with_suffix(".loaded").exists()


def test_compile_wrapper_rollback_and_diagnostic(tmp_path, capsys):
    from zlang.cli import main

    args, action, wrapper, output = _compile_action(tmp_path)
    for fault in (
        "pass", "raise SystemExit(0)", "output.mkdir(); raise RuntimeError('broken')",
        "output.mkdir(); (output/'top.sv').write_text('other')",
        "output.mkdir(); (output/'top.sv').symlink_to(project)",
        "output.symlink_to(project.parent)",
        "output.mkdir(); (output/'top.sv').write_text(artifact.text); project.write_text('')",
    ):
        wrapper.write_text(TRUSTED_WRAPPER.split("    output.mkdir()")[0] + f"    print(42)\n    {fault}\n")
        assert main(args + action + ["--diagnostic-format", "json"]) == 1
        streams = capsys.readouterr()
        assert not streams.out
        assert json.loads(streams.err)["code"] == "ZL-EXPORT-001"
        assert not output.exists() and not list(output.parent.glob(".zlang-export-*"))


def test_compile_wrapper_cannot_replace_concurrent_directory(tmp_path):
    from zlang.cli import main

    args, action, wrapper, output = _compile_action(tmp_path)
    wrapper.write_text(TRUSTED_WRAPPER + "    (output.parent / 'example').mkdir()\n")
    assert main(args + action) == 1
    assert output.is_dir() and not list(output.iterdir())
    assert not list(output.parent.glob(".zlang-export-*"))


def test_compile_wrapper_rechecks_bytes_before_execution(tmp_path, monkeypatch, capsys):
    from zlang.cli import main
    from zlang import cli_command

    args, action, wrapper, output = _compile_action(tmp_path)

    def replace_after_emit(*params, **options):
        product = emit_artifact(*params, **options)
        wrapper.write_text(TRUSTED_WRAPPER + "\n# changed\n")
        return product

    monkeypatch.setattr(cli_command.sv_backend, "emit_artifact", replace_after_emit)
    assert main(args + action) == 1
    assert "wrapper changed" in capsys.readouterr().err
    assert not wrapper.with_suffix(".loaded").exists() and not output.exists()

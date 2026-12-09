"""Real tool controls for exported RTL, independent of any application project."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.integration.test_project_export import _physical, _project, _write_descriptor
from tests.support.stdlib_formal import run
from zlang import sim
from zlang.export_topology import validate_synthesis_topology
from zlang.ir.formal import FormalStatus, ProofMode
from zlang.project_export import export_project
from zlang.workspace import update_project_lock


def _tool(name):
    value = shutil.which(name)
    assert value is not None, f"UNAVAILABLE: required export execution tool {name}"
    return value


def test_mixed_sram_types_use_independent_mapping_contracts(tmp_path):
    source, project = _project(tmp_path, banks=2)
    pdk, descriptor = _physical(tmp_path, project, 2)
    from tests.integration.test_project_export import RAM, MAPPING, MACRO
    from copy import deepcopy
    import hashlib

    other_model = (
        RAM.replace("RamPins", "OtherPins")
        .replace("RamModel", "OtherModel")
        .replace("module Ram:", "module OtherRam:")
        .replace("a:u3", "a:u4")
        .replace("mem<u8,8>", "mem<u8,16>")
    )
    source.write_text(
        source.read_text()
        .replace("module tt_um_counter", other_model + "module tt_um_counter")
        .replace("bank1:Ram", "bank1:OtherRam")
        .replace(
            "bank1:OtherRam { re=ena we=ena & ui_in[7] a=bitcast<u3>(ui_in[2:0])",
            "bank1:OtherRam { re=ena we=ena & ui_in[7] a=bitcast<u4>(ui_in[3:0])",
        )
    )
    (tmp_path / "rtl/ram.sv").write_text(
        MACRO
        + MACRO.replace("ExampleRam", "ExampleMem")
        .replace("[2:0] a", "[3:0] a")
        .replace("cells[0:7]", "cells[0:15]")
        .replace("i<8", "i<16")
    )
    project.write_text(
        project.read_text().replace(
            'external-mappings=["ram"]', 'external-mappings=["ram","other"]'
        )
        + MAPPING.replace("external-mappings.ram", "external-mappings.other")
        .replace('logical-module="Ram"', 'logical-module="OtherRam"')
        .replace('physical-module="ExampleRam"', 'physical-module="ExampleMem"')
    )
    original = descriptor["macros"]["ram"]
    other = deepcopy(original)
    original["instances"] = {"bank0": original["instances"]["bank0"]}
    other.update(
        cell="ExampleMem", depth=16, instances={"bank1": other["instances"]["bank1"]}
    )
    for kind, view in other["views"].items():
        payload = (
            (pdk / view["path"]).read_bytes().replace(b"ExampleRam", b"ExampleMem")
        )
        name = "other." + kind
        (pdk / name).write_bytes(payload)
        other["views"][kind] = {
            "path": name,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    descriptor["macros"]["other"] = other
    _write_descriptor(tmp_path, project, descriptor)
    out = tmp_path / "out"
    receipt = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=out
    )
    assert sorted(row["memory"]["depth"] for row in receipt["expected_macros"]) == [
        8,
        16,
    ]
    result = subprocess.run(
        [
            _tool("yosys"),
            "-Q",
            "-T",
            "-p",
            "read_verilog -sv src/project.sv; hierarchy -check -top tt_um_counter; proc; opt_clean; memory_collect; write_json netlist.json",
        ],
        cwd=out,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        validate_synthesis_topology(
            json.loads((out / "netlist.json").read_text()),
            "tt_um_counter",
            receipt["expected_macros"],
        )["count"]
        == 2
    )


@pytest.mark.parametrize("nested", [False, True])
def test_exported_ram_native_icarus_and_actual_synthesis(tmp_path, nested):
    source, project = _project(tmp_path, banks=1)
    pdk, descriptor = _physical(tmp_path, project, 1)
    if nested:
        path = tmp_path / "rtl/ram.sv"
        path.write_text(
            path.read_text()
            + """module RamAdapter(input clk,rst_n,re,we,input [2:0] a,input [7:0] d,output [7:0] q);
ExampleRam storage(.clk(clk),.rst_n(rst_n),.re(re),.we(we),.a(a),.d(d),.q(q));endmodule
"""
        )
        project.write_text(
            project.read_text().replace(
                'physical-module="ExampleRam"', 'physical-module="RamAdapter"'
            )
        )
        descriptor["macros"]["ram"]["leaf-path"] = "storage"
        _write_descriptor(tmp_path, project, descriptor)
    output = tmp_path / "out"
    receipt = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=output
    )
    # Independent old-state scoreboard includes hold and reset-preserved words.
    stimuli = [
        (0, 0, 1),
        (128 + 3, 91, 1),
        (3, 0, 1),
        (3, 0, 0),
        (128 + 3, 42, 1),
        (3, 0, 1),
    ]
    expected = [0, 0, 91, 91, 91, 42]
    with sim.load(source, project=project, profile="asic", engine="native") as dut:
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.reset("rst_n", asserted=False)
        for (address, value, enable), q in zip(stimuli, expected, strict=True):
            dut.set("ui_in", address)
            dut.set("uio_in", value)
            dut.set("ena", enable)
            dut.edge("clk")
            dut.eval()
            assert dut.get("uo_out") == q
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.eval()
        assert dut.get("uo_out") == 0
        dut.reset("rst_n", asserted=False)
        dut.edge("clk")
        dut.eval()
        assert dut.get("uo_out") == 42
    actions = "\n".join(
        f'@(negedge clk);ui_in={a};uio_in={v};ena={en};tick();if(uo_out!==8\'d{q})$fatal(1,"old-state mismatch");'
        for (a, v, en), q in zip(stimuli, expected, strict=True)
    )
    bench = output / "tb.sv"
    bench.write_text(
        """module tb;
reg clk=0,rst_n=0,ena=0;reg [7:0] ui_in=0,uio_in=0;wire [7:0] uo_out,uio_out,uio_oe;
tt_um_counter dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst_n=1;
"""
        + actions
        + """
@(negedge clk);rst_n=0;tick();if(uo_out!==0)$fatal;
@(negedge clk);rst_n=1;tick();if(uo_out!==42)$fatal;$finish;end endmodule
"""
    )
    image = output / "tb.vvp"
    compiled = subprocess.run(
        [
            _tool("iverilog"),
            "-g2012",
            "-s",
            "tb",
            "-o",
            str(image),
            str(output / "src/project.sv"),
            str(bench),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert compiled.returncode == 0, compiled.stderr
    simulated = subprocess.run(
        [_tool("vvp"), str(image)], capture_output=True, text=True, timeout=30
    )
    assert simulated.returncode == 0, simulated.stdout + simulated.stderr
    script = "read_verilog -sv src/project.sv; hierarchy -check -top tt_um_counter; proc; opt_clean; memory_collect; check; write_json netlist.json"
    synthesized = subprocess.run(
        [_tool("yosys"), "-Q", "-T", "-p", script],
        cwd=output,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert synthesized.returncode == 0, synthesized.stdout + synthesized.stderr
    netlist = json.loads((output / "netlist.json").read_text())
    assert (
        validate_synthesis_topology(
            netlist, "tt_um_counter", receipt["expected_macros"]
        )["count"]
        == 1
    )
    # A wrong physical leaf path must be caught by the real cell graph, even
    # when source-level counts and the independent model are unchanged.
    broken = [
        dict(receipt["expected_macros"][0], physical_path="bank0.external_impl.missing")
    ]
    with pytest.raises(ValueError, match="topology"):
        validate_synthesis_topology(netlist, "tt_um_counter", broken)


@pytest.mark.parametrize("mutated", [False, True])
def test_exported_ram_actual_rtl_independent_proof_and_collision_fault(
    tmp_path, mutated
):
    source, project = _project(tmp_path, banks=1)
    pdk, _ = _physical(tmp_path, project, 1)
    if mutated:
        path = tmp_path / "rtl/ram.sv"
        path.write_text(
            path.read_text().replace("q<=cells[a]", "q<=(we ? d : cells[a])")
        )
        update_project_lock(project)
    out = tmp_path / "out"
    export_project(source, project=project, profile="asic", pdk_root=pdk, output=out)
    reference = """module contract(input clk,rst_n,ena,input [7:0] ui_in,uio_in);
wire [7:0] uo_out,uio_out,uio_oe;tt_um_counter dut(.*);
reg [7:0] words[0:7];integer i;initial for(i=0;i<8;i=i+1) words[i]=0;
reg [7:0] expected_q;reg started=0;
always @(posedge clk) begin
 if(!started) assume(!rst_n);
 started<=1;
end
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) expected_q<=0;
 else if(ena) begin
  expected_q<=words[ui_in[2:0]];
  if(ui_in[7]) words[ui_in[2:0]]<=uio_in;
 end
end
always @* if(started) begin
 assert(uo_out==expected_q);
 assert(uio_out==(ui_in ^ uio_in));
 assert(uio_oe==0);
end
endmodule
"""
    result = run(
        (out / "src/project.sv").read_text(),
        reference,
        tmp_path / "formal",
        ProofMode.PROVE,
    )
    assert result.status is (FormalStatus.FAILED if mutated else FormalStatus.PROVEN), (
        result.reason
    )


@pytest.mark.parametrize("opaque", [False, True])
def test_export_synthesis_asserts_structure_but_allows_declared_blackboxes(
    tmp_path, monkeypatch, opaque
):
    from pathlib import Path
    from zlang.export_profile import ProjectExportError
    from zlang.export_synthesis import check_synthesis
    import zlang.export_synthesis as stage

    source, project = _project(tmp_path, banks=1)
    pdk, _ = _physical(tmp_path, project, 1)
    rtl = """module ExampleRam(input clk,rst_n,re,we,input [2:0] a,input [7:0] d,output [7:0] q);
wire [7:0] missing; assign q=missing; endmodule
"""
    if opaque:
        rtl = "(* blackbox *) " + rtl.replace(
            "wire [7:0] missing; assign q=missing; ", ""
        )
    (tmp_path / "rtl/ram.sv").write_text(rtl)
    update_project_lock(project)
    output = tmp_path / "out"
    receipt = export_project(
        source, project=project, profile="asic", pdk_root=pdk, output=output
    )
    yosys = Path(_tool("yosys"))

    class Tools:
        # Isolate tool admission in this test, but execute the real Yosys child.
        def executable(self, name):
            return yosys

        def environment(self, output):
            import os

            return dict(os.environ)

        def verify(self):
            pass

        identity = "synthetic-tool-admission-only"

        def tool_record(self, name):
            return {"name": name}

    monkeypatch.setattr(stage, "load_toolchain", lambda path: Tools())
    manifest = tmp_path / "tool-admission-fixture.json"
    manifest.write_text("{}")
    if opaque:
        check_synthesis(output, receipt, manifest)
        assert (
            receipt["state"] == "synthesis_checked" and receipt["synthesis"] == "PASS"
        )
        assert receipt["stages"][0]["topology"]["count"] == 1
    else:
        with pytest.raises(ProjectExportError, match="synthesis did not complete"):
            check_synthesis(output, receipt, manifest)
        assert receipt["synthesis"] == "failed"
        assert receipt["stages"][0]["returncode"] != 0
        logs = (output / "synthesis.stdout.log").read_text() + (
            output / "synthesis.stderr.log"
        ).read_text()
        assert "has no driver" in logs and "check -assert" in logs
    assert receipt["stages"][0]["timeout_seconds"] == 30

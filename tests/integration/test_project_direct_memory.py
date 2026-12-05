import shutil
from dataclasses import replace
import subprocess
import pytest
from zlang import sim
from zlang.backend.external import (
    load_profile_external_mappings,
    ordinary_module_model_identity,
    OrdinaryMappingIncompatible,
    validate_direct_memory_model,
)
from zlang.backend.systemverilog import emit_target_artifact
from zlang.backend.systemverilog.errors import SystemVerilogEmissionError
from zlang.compiler import compile_file
from zlang.ir.expressions import RegisterRef
from zlang.workspace import load_project_workspace, update_project_lock

SOURCE = """module Top {
 clock clk reset rst
 in read_enable,write_enable:bit in address:u2 in data:u32 in mask:bits<4> out q:u32
 memory mem:mem<u32,4> @clk { read_write_port a init 6 read_latency 1 collision old reset {contents preserve read_data clear} }
 mem.a.read_enable=read_enable mem.a.write_enable=write_enable mem.a.address=address mem.a.write_data=data mem.a.write_mask=mask
 q=mem.a.read_data
}"""
HDL = """module UserRam(input clk,rst,re,we,input [1:0] addr,input [31:0] din,input [3:0] mask,output reg [31:0] dout);
reg [31:0] mem[0:3];integer i,j;initial for(i=0;i<4;i=i+1)mem[i]=6;
always @(posedge clk) if(rst)dout<=0;else begin if(re)dout<=mem[addr];if(we)for(j=0;j<4;j=j+1)if(mask[j])mem[addr][8*j+:8]<=din[8*j+:8];end
endmodule"""


@pytest.mark.parametrize("operator", [None, "^", "&", "|"])
def test_direct_user_ram(tmp_path, operator):
    (tmp_path / "src").mkdir()
    (tmp_path / "rtl").mkdir()
    src = tmp_path / "src/top.zhl"
    source = SOURCE
    if operator:
        source = source.replace("out q:u32", "out q:u32 out echo:u32").replace(
            "q=mem.a.read_data", f"q=mem.a.read_data echo=mem.a.read_data {operator} data"
        )
    src.write_text(source)
    (tmp_path / "rtl/ram.sv").write_text(HDL)
    manifest = tmp_path / "zlang.toml"
    manifest.write_text("""schema=1
[project]
name="example.directmemory"
version="1"
source-root="src"
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["ram"]
[external-mappings.ram]
logical-module="Top"
backend="systemverilog"
physical-module="UserRam"
sources=["rtl/ram.sv"]
[external-mappings.ram.ports]
clk="clk"
rst="rst"
read_enable="re"
write_enable="we"
address="addr"
write_data="din"
write_mask="mask"
read_data="dout"
""")
    update_project_lock(manifest)
    original = compile_file(src, top="Top", project=manifest)
    model = ordinary_module_model_identity(original.ir)
    manifest.write_text(
        manifest.read_text().replace(
            'physical-module="UserRam"',
            f'physical-module="UserRam"\nmodel-identity="{model}"\noperation="memory"\nmemory-collision="old"\nmemory-width=32\nmemory-depth=4\nmemory-latency=1\nmemory-reset="preserve_clear"\nmemory-initial-value=6',
        )
    )
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    assert (
        result.implementation_graph.architecture_template_identity
        == "project.mapped_memory.v1"
    )
    workspace = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(
        workspace.manifest, workspace.lock, "asic", result.ir
    )
    with pytest.raises(OrdinaryMappingIncompatible, match="one assignment per output"):
        validate_direct_memory_model(replace(result.ir, assignments=result.ir.assignments * 2))
    invalid = replace(result.ir.assignments[0], expression=RegisterRef("other_state", result.ir.assignments[0].expression.type))
    with pytest.raises(OrdinaryMappingIncompatible, match="unsupported direct memory output expression"):
        validate_direct_memory_model(replace(result.ir, assignments=(invalid, *result.ir.assignments[1:])))
    with pytest.raises(SystemVerilogEmissionError, match="stale physical"):
        changed = replace(mappings[0], memory_contract=(("memory_width", 16),))
        emit_target_artifact(result.ir, result.implementation_graph, external_mappings=(changed,))
    artifact = emit_target_artifact(
        result.ir, result.implementation_graph, external_mappings=mappings
    )
    assert "UserRam mapped_memory" in artifact.text
    with sim.load(
        src, top="Top", project=manifest, profile="asic", engine="native"
    ) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        for k, v in {
            "read_enable": 1,
            "write_enable": 1,
            "address": 1,
            "data": 0x11223344,
            "mask": 15,
        }.items():
            dut.set(k, v)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 6
        dut.set("data", 0xAABBCCDD)
        dut.set("mask", 5)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 0x11223344
        dut.set("write_enable", 0)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 0x11BB33DD
        if operator:
            expected = {"^": 0x11BB33DD ^ 0xAABBCCDD,
                        "&": 0x11BB33DD & 0xAABBCCDD,
                        "|": 0x11BB33DD | 0xAABBCCDD}[operator]
            assert dut.get("echo") == expected
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 0
        dut.reset("rst", asserted=False)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 0x11BB33DD
    with sim.load(src, top="Top", project=manifest, profile="asic", engine="native", logic_state=True) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        for name, value in {"read_enable": 0, "write_enable": 1, "address": 1, "mask": 15}.items():
            dut.set(name, value)
        dut.set_logic("data", "10XX01UU" + "0" * 24)
        dut.edge("clk")
        for name, value in {"read_enable": 1, "write_enable": 0, "data": 0}.items():
            dut.set(name, value)
        dut.edge("clk")
        dut.eval()
        expected_bits = "10xx01xx" + "0" * 24
        assert dut.get_logic("q").to_bits() == expected_bits
        if operator:
            assert dut.get_logic("echo").to_bits() == ("0" * 32 if operator == "&" else expected_bits)
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus unavailable")
    rtl = tmp_path / "design.sv"
    rtl.write_text(artifact.text)
    tb = tmp_path / "tb.sv"
    tb.write_text("""module tb;reg clk=0,rst=1,read_enable=0,write_enable=0;reg [1:0] address=1;reg [31:0] data=0;reg [3:0] mask=0;wire [31:0] q,echo;Top dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst=0;read_enable=1;write_enable=1;data=32'h11223344;mask=15;tick();if(q!==6)$fatal;
@(negedge clk);data=32'haabbccdd;mask=5;tick();if(q!==32'h11223344)$fatal;
@(negedge clk);write_enable=0;tick();if(q!==32'h11bb33dd)$fatal;
@(negedge clk);rst=1;tick();if(q!==0)$fatal;@(negedge clk);rst=0;tick();if(q!==32'h11bb33dd)$fatal;$finish;end endmodule""")
    image = tmp_path / "test.vvp"
    subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(tb)],
        check=True,
        timeout=30,
    )
    subprocess.run(["vvp", str(image)], check=True, timeout=30)

    yosys = shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys unavailable")
    miter = tmp_path / "miter.sv"
    miter.write_text("""module Miter(input clk,rst,read_enable,write_enable,input [1:0] address,input [31:0] data,input [3:0] mask);
wire [31:0] q,echo;reg [31:0] refq;reg [31:0] memory[0:3];integer i,j;
initial for(i=0;i<4;i=i+1)memory[i]=6;
Top dut(.*);always @(posedge clk) begin
 if(rst)refq<=0;else begin if(read_enable)refq<=memory[address];
 if(write_enable)for(j=0;j<4;j=j+1)if(mask[j])memory[address][8*j+:8]<=data[8*j+:8];
 assert(q==refq);end end endmodule""")

    if operator:
        miter.write_text(miter.read_text().replace("assert(q==refq);", f"assert(q==refq);assert(echo==(refq{operator}data));"))

    def prove(candidate):
        command = f"read_verilog -formal -sv {candidate} {miter}; prep -top Miter -flatten; async2sync; memory_map; opt; sat -seq 8 -set-at 1 rst 1 -prove-asserts -verify"
        return subprocess.run(
            [yosys, "-Q", "-T", "-p", command],
            capture_output=True,
            text=True,
            timeout=30,
        )

    valid = prove(rtl)
    assert valid.returncode == 0, valid.stdout + valid.stderr
    mutant = tmp_path / "mutant.sv"
    assert "if(mask[j])" in artifact.text
    mutant.write_text(artifact.text.replace("if(mask[j])", "if(mask[3-j])"))
    broken = prove(mutant)
    assert broken.returncode != 0 and "model found: FAIL" in broken.stdout

    from zlang.simulation_compare import SimulationComparisonError, compare_program
    events = [
        {"reset": {"rst": True}, "edges": ["clk"], "set": {"read_enable": 0, "write_enable": 0, "address": 1, "data": 0, "mask": 0}},
        {"reset": {"rst": False}, "edges": ["clk"], "set": {"read_enable": 1, "write_enable": 1, "data": 0x11223344, "mask": 15}},
        {"edges": ["clk"], "set": {"data": 0xaabbccdd, "mask": 5}},
        {"edges": ["clk"], "set": {"write_enable": 0}},
    ]
    program = sim.compile(src, top="Top", project=manifest, profile="asic")
    result = compare_program(program, events, simulator="iverilog", artifact_directory=tmp_path / "compare", timeout=30)
    assert result.native_trace == result.rtl_trace
    macro = tmp_path / "rtl/ram.sv"
    macro.write_text(HDL.replace("if(mask[j])", "if(mask[3-j])"))
    update_project_lock(manifest)
    program = sim.compile(src, top="Top", project=manifest, profile="asic")
    with pytest.raises(SimulationComparisonError, match="simulation mismatch"):
        compare_program(program, events, simulator="iverilog", artifact_directory=tmp_path / "compare-mutant", timeout=30)
    macro.write_text(HDL)
    update_project_lock(manifest)
    original_manifest = manifest.read_text()
    manifest.write_text(original_manifest.replace("memory-width=32", "memory-width=31"))
    update_project_lock(manifest)
    with pytest.raises(OrdinaryMappingIncompatible, match="dimensions"):
        compile_file(src, top="Top", project=manifest, profile="asic")
    manifest.write_text(original_manifest)
    update_project_lock(manifest)


def test_preferred_fallback_verifies_pinned_hdl(tmp_path):
    # Reuse the full project fixture to make both the incompatible contract and
    # the subsequent stale HDL independently observable.
    test_direct_user_ram(tmp_path, None)
    manifest = tmp_path / "zlang.toml"
    manifest.write_text(manifest.read_text().replace('backend-mode="required"',
        'backend-mode="required"\nmapping-mode="preferred"').replace(
        'memory-width=32', 'memory-width=31'))
    update_project_lock(manifest)
    src = tmp_path / "src/top.zhl"
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    assert result.implementation_graph.architecture_template_identity != "project.mapped_memory.v1"
    (tmp_path / "rtl/ram.sv").write_text(HDL + "\n// changed after lock\n")
    with pytest.raises((ValueError, RuntimeError), match="dirty|lock|digest|hash"):
        compile_file(src, top="Top", project=manifest, profile="asic")

import shutil
import subprocess
import pytest
from zlang import sim
from zlang.backend.external import load_profile_external_mappings
from zlang.backend.systemverilog import emit
from zlang.compiler import compile_file, compile_source
from zlang.semantic.errors import SemanticError
from zlang.workspace import load_project_workspace, update_project_lock

SOURCE = """interface Pins {
 clock clk reset rst @clk
 in a_re,a_we:bit in a_addr:u8 in a_data:u32
 in b_re:bit in b_addr:u8 out a_q,b_q:u32
 timing { latency 1 ii 1 }
}
module Model:Pins {
 memory table:mem<u32,256> @clk {
  read_write_port a read_port b init 6 read_latency 1 collision old
  reset { contents preserve read_data clear }
 }
 table.a.read_enable=a_re table.a.write_enable=a_we table.a.address=a_addr table.a.write_data=a_data
 table.b.read_enable=b_re table.b.address=b_addr
 a_q=table.a.read_data b_q=table.b.read_data
}
extern module Leaf:Pins { model Model }
module Top {
 clock clk reset rst @clk
 in a_re,a_we:bit in a_addr:u8 in a_data:u32
 in b_re:bit in b_addr:u8 out a_q,b_q:u32
 d:Leaf { a_re a_we a_addr a_data b_re b_addr }
 a_q=d.a_q b_q=d.b_q
}"""
MACRO = """module Macro(input clk,rst,a_re,a_we,b_re,input [7:0] a_addr,b_addr,input [31:0] a_data,output reg [31:0] a_q,b_q);
reg [31:0] mem[0:255];integer i;initial for(i=0;i<256;i=i+1)mem[i]=6;
always @(posedge clk) begin if(rst)begin a_q<=0;b_q<=0;end else begin
 if(a_re)a_q<=mem[a_addr]; if(b_re)b_q<=mem[b_addr]; if(a_we)mem[a_addr]<=a_data;
end end endmodule"""


def test_user_defined_1rw1r_project_native_and_icarus(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "rtl").mkdir()
    src = tmp_path / "src/top.zhl"
    src.write_text(SOURCE)
    (tmp_path / "rtl/macro.sv").write_text(MACRO)
    manifest = tmp_path / "zlang.toml"
    manifest.write_text("""schema=1
[project]
name="example.ram"
version="1"
source-root="src"
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["ram"]
[external-mappings.ram]
logical-module="Leaf"
backend="systemverilog"
physical-module="Macro"
memory-collision="old"
sources=["rtl/macro.sv"]
[external-mappings.ram.ports]
clk="clk"
rst="rst"
a_re="a_re"
a_we="a_we"
a_addr="a_addr"
a_data="a_data"
b_re="b_re"
b_addr="b_addr"
a_q="a_q"
b_q="b_q"
""")
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    with sim.load(
        src, top="Top", engine="native", project=manifest, profile="asic"
    ) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)

        def cycle(**kwargs):
            values = {
                "a_re": 0,
                "a_we": 0,
                "a_addr": 0,
                "a_data": 0,
                "b_re": 0,
                "b_addr": 0,
            }
            values.update(kwargs)
            for name, value in values.items():
                dut.set(name, value)
            dut.edge("clk")
            dut.eval()
            return dut.get("a_q"), dut.get("b_q")

        assert cycle(a_re=1, b_re=1, a_addr=255, b_addr=255) == (6, 6)
        assert cycle(a_re=1, a_we=1, b_re=1, a_addr=255, b_addr=255, a_data=33) == (
            6,
            6,
        )
        assert cycle(a_re=1, b_re=1, a_addr=255, b_addr=255) == (33, 33)
        assert cycle(a_we=1, a_addr=255, a_data=44) == (33, 33)
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.eval()
        assert (dut.get("a_q"), dut.get("b_q")) == (0, 0)
        dut.reset("rst", asserted=False)
        assert cycle(a_re=1, b_re=1, a_addr=255, b_addr=255) == (44, 44)
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    rtl = tmp_path / "top.sv"
    rtl.write_text(emit(result.ir, external_mappings=mappings))
    bench = tmp_path / "tb.sv"
    bench.write_text("""module tb;
reg clk=0,rst=1,a_re=0,a_we=0,b_re=0;reg [7:0] a_addr=0,b_addr=0;reg [31:0] a_data=0;wire [31:0] a_q,b_q; Top dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst=0;a_re=1;b_re=1;a_addr=255;b_addr=255;tick();if(a_q!==6||b_q!==6)$fatal;
@(negedge clk);a_we=1;a_data=33;tick();if(a_q!==6||b_q!==6)$fatal;
@(negedge clk);a_we=0;tick();if(a_q!==33||b_q!==33)$fatal;
@(negedge clk);a_re=0;b_re=0;a_we=1;a_data=44;tick();if(a_q!==33||b_q!==33)$fatal;
@(negedge clk);rst=1;tick();if(a_q!==0||b_q!==0)$fatal;
@(negedge clk);rst=0;a_we=0;a_re=1;b_re=1;tick();if(a_q!==44||b_q!==44)$fatal;$finish;end endmodule""")
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus unavailable")
    image = tmp_path / "tb"
    subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run(["vvp", str(image)], check=True, timeout=30)


def test_unsupported_collisions_are_rejected():
    for mode in ("new", "no_change"):
        with pytest.raises(SemanticError, match="requires old collision"):
            compile_source(
                SOURCE.replace("collision old", "collision " + mode), top="Top"
            )


def test_1rw1r_actual_rtl_equivalence_and_mutation(tmp_path):
    from zlang.backend.external import ExternalPhysicalMapping

    yosys = shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys unavailable")
    source = (
        SOURCE.replace("a_addr:u8", "a_addr:u2")
        .replace("b_addr:u8", "b_addr:u2")
        .replace("mem<u32,256>", "mem<u32,4>")
    )
    model = compile_source(source, top="Model").ir
    top = compile_source(source, top="Top").ir
    contract = top.children[0].external_contract
    macro = (
        MACRO.replace("[7:0]", "[1:0]")
        .replace("[0:255]", "[0:3]")
        .replace("i<256", "i<4")
    )
    pins = (
        "clk",
        "rst",
        "a_re",
        "a_we",
        "a_addr",
        "a_data",
        "b_re",
        "b_addr",
        "a_q",
        "b_q",
    )
    mapping = ExternalPhysicalMapping.from_text(
        backend="direct_systemverilog",
        logical_extern_identity=contract.semantic_identity,
        physical_module_name="Macro",
        port_map=tuple((p, p) for p in pins),
        source_text=macro,
        memory_collision="old",
    )
    model_path = tmp_path / "model.sv"
    model_path.write_text(emit(model))
    dut_path = tmp_path / "dut.sv"
    dut_path.write_text(emit(top, external_mappings=(mapping,)))
    miter = tmp_path / "miter.sv"
    miter.write_text("""module Miter(input clk,rst,a_re,a_we,b_re,input [1:0] a_addr,b_addr,input [31:0] a_data);
wire [31:0] a_q,b_q,ra,rb; Top dut(.*);
Model reference(.clk(clk),.rst(rst),.a_re(a_re),.a_we(a_we),.a_addr(a_addr),.a_data(a_data),.b_re(b_re),.b_addr(b_addr),.a_q(ra),.b_q(rb));
always @(posedge clk) if(!rst)begin assert(a_q==ra);assert(b_q==rb);end endmodule""")

    def run(candidate):
        cmd = f"read_verilog -formal -sv {model_path} {candidate} {miter}; prep -top Miter -flatten; async2sync; memory_map; opt; sat -seq 8 -set-at 1 rst 1 -prove-asserts -verify"
        return subprocess.run(
            [yosys, "-Q", "-T", "-p", cmd], capture_output=True, text=True, timeout=30
        )

    good = run(dut_path)
    assert good.returncode == 0, good.stdout + good.stderr
    mutant = tmp_path / "mutant.sv"
    before = "if(b_re)b_q<=mem[b_addr]"
    assert before in dut_path.read_text()
    mutant.write_text(dut_path.read_text().replace(before, "if(b_re)b_q<=~mem[b_addr]"))
    bad = run(mutant)
    assert bad.returncode != 0 and "model found: FAIL" in bad.stdout


def test_1rw1r_native_four_state_preserves_isolation(tmp_path):
    src = tmp_path / "top.zhl"
    src.write_text(SOURCE)
    with sim.load(src, top="Top", engine="native", logic_state=True) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        for name, value in {
            "a_re": 0,
            "a_we": 1,
            "a_addr": 3,
            "b_re": 1,
            "b_addr": 4,
        }.items():
            dut.set(name, value)
        dut.set_logic("a_data", "10XX01UU" + "0" * 24)
        dut.edge("clk")
        dut.eval()
        assert dut.get_logic("b_q").to_bits() == "0" * 29 + "110"
        dut.set("a_we", 0)
        dut.set("a_re", 1)
        dut.edge("clk")
        dut.eval()
        assert dut.get_logic("a_q").to_bits() == "10xx01xx" + "0" * 24


def test_external_one_rw_one_r_byte_mask_native(tmp_path):
    source = SOURCE.replace(
        "in a_re,a_we:bit in a_addr:u8 in a_data:u32",
        "in a_re,a_we:bit in a_addr:u8 in a_data:u32 in mask:bits<4>",
    )
    source = source.replace(
        "table.a.write_data=a_data", "table.a.write_data=a_data table.a.write_mask=mask"
    )
    source = source.replace(
        "a_addr a_data b_re b_addr }", "a_addr a_data mask b_re b_addr }"
    )
    src = tmp_path / "mask.zhl"
    src.write_text(source)
    with sim.load(src, top="Top", engine="native") as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        for name, value in {
            "a_re": 0,
            "a_we": 1,
            "a_addr": 1,
            "a_data": 0x11223344,
            "b_re": 0,
            "b_addr": 1,
            "mask": 15,
        }.items():
            dut.set(name, value)
        dut.edge("clk")
        dut.set("a_data", 0xAABBCCDD)
        dut.set("mask", 5)
        dut.edge("clk")
        dut.set("a_we", 0)
        dut.set("a_re", 1)
        dut.set("b_re", 1)
        dut.edge("clk")
        dut.eval()
        assert (dut.get("a_q"), dut.get("b_q")) == (0x11BB33DD, 0x11BB33DD)


def test_external_one_rw_one_r_byte_mask_iverilog(tmp_path):
    from zlang.backend.external import ExternalPhysicalMapping

    source = SOURCE.replace(
        "in a_re,a_we:bit in a_addr:u8 in a_data:u32",
        "in a_re,a_we:bit in a_addr:u8 in a_data:u32 in mask:bits<4>",
    )
    source = source.replace(
        "table.a.write_data=a_data", "table.a.write_data=a_data table.a.write_mask=mask"
    )
    source = source.replace(
        "a_addr a_data b_re b_addr }", "a_addr a_data mask b_re b_addr }"
    )
    module = compile_source(source, top="Top").ir
    contract = module.children[0].external_contract
    macro = """module MaskedRam(input clk,rst,a_re,a_we,b_re,input [7:0] a_addr,b_addr,input [31:0] a_data,input [3:0] mask,output reg [31:0] a_q,b_q);
reg [31:0] mem[0:255]; integer i,j; initial for(i=0;i<256;i=i+1)mem[i]=6;
always @(posedge clk) begin if(rst)begin a_q<=0;b_q<=0;end else begin
if(a_re)a_q<=mem[a_addr]; if(b_re)b_q<=mem[b_addr];
if(a_we) for(j=0;j<4;j=j+1) if(mask[j]) mem[a_addr][8*j+:8]<=a_data[8*j+:8];
end end endmodule"""
    pins = (
        "clk",
        "rst",
        "a_re",
        "a_we",
        "a_addr",
        "a_data",
        "mask",
        "b_re",
        "b_addr",
        "a_q",
        "b_q",
    )
    mapping = ExternalPhysicalMapping.from_text(
        backend="direct_systemverilog",
        logical_extern_identity=contract.semantic_identity,
        physical_module_name="MaskedRam",
        port_map=tuple((p, p) for p in pins),
        source_text=macro,
        memory_collision="old",
    )
    rtl = tmp_path / "top.sv"
    rtl.write_text(emit(module, external_mappings=(mapping,)))
    bench = tmp_path / "tb.sv"
    bench.write_text("""module tb;
reg clk=0,rst=1,a_re=0,a_we=0,b_re=0;reg [7:0] a_addr=1,b_addr=1;reg [31:0] a_data=0;reg [3:0] mask=0;wire [31:0] a_q,b_q;Top dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst=0;a_we=1;mask=15;a_data=32'h11223344;tick();
@(negedge clk);mask=5;a_data=32'haabbccdd;tick();
@(negedge clk);a_we=0;a_re=1;b_re=1;tick();if(a_q!==32'h11bb33dd||b_q!==32'h11bb33dd)$fatal;$finish;end endmodule""")
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus unavailable")
    image = tmp_path / "mask.vvp"
    subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run(["vvp", str(image)], check=True, timeout=30)

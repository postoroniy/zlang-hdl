from dataclasses import replace
import shutil
import subprocess
import pytest
from zlang import sim
from zlang.backend.external import ExternalMappingError, load_profile_external_mappings
from zlang.backend.systemverilog import emit
from zlang.compiler import compile_file, compile_source
from zlang.project import ProjectLock, ProjectManifest
from zlang.workspace import load_project_workspace, update_project_lock

source = """
interface Pins {
 clock clk reset rst @clk
 in a_re,a_we:bit in a_addr:u9 in a_data:u32
 in b_re,b_we:bit in b_addr:u9 in b_data:u32
 out a_q:u32 out b_q:u32
 timing { latency 1 ii 1 }
}
module Model:Pins {
 memory table:mem<u32,512> @clk {
  read_write_port a read_write_port b init 6
  read_latency 1 collision old write_priority a > b
  reset { contents preserve read_data clear }
 }
 table.a.read_enable=a_re table.a.write_enable=a_we table.a.address=a_addr table.a.write_data=a_data
 table.b.read_enable=b_re table.b.write_enable=b_we table.b.address=b_addr table.b.write_data=b_data
 a_q=table.a.read_data b_q=table.b.read_data
}
extern module Leaf:Pins { model Model }
module Top {
 clock clk reset rst @clk
 in a_re,a_we:bit in a_addr:u9 in a_data:u32
 in b_re,b_we:bit in b_addr:u9 in b_data:u32
 out a_q:u32 out b_q:u32
 d:Leaf { a_re a_we a_addr a_data b_re b_we b_addr b_data }
 a_q=d.a_q b_q=d.b_q
}
"""

MACRO = """module Macro(input clk,rst,a_re,a_we,b_re,b_we,input [8:0] a_addr,b_addr,input [31:0] a_data,b_data,output reg [31:0] a_q,b_q);
reg [31:0] mem [0:511];integer i; initial for(i=0;i<512;i=i+1)mem[i]=6;
always @(posedge clk) begin
 if(rst) begin a_q<=0;b_q<=0;end else begin
  if(a_re) a_q<=mem[a_addr]; if(b_re) b_q<=mem[b_addr];
  if(b_we && !(a_we && a_addr==b_addr))mem[b_addr]<=b_data;
  if(a_we)mem[a_addr]<=a_data;
 end end endmodule
"""


def setup(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "rtl").mkdir()
    (tmp_path / "src/top.zhl").write_text(source)
    (tmp_path / "rtl/macro.sv").write_text(MACRO)
    manifest = tmp_path / "zlang.toml"
    manifest.write_text("""schema=1
[project]
name="example.dual"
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
memory-write-priority=["a", "b"]
sources=["rtl/macro.sv"]
[external-mappings.ram.ports]
clk="clk"
rst="rst"
a_re="a_re"
a_we="a_we"
a_addr="a_addr"
a_data="a_data"
b_re="b_re"
b_we="b_we"
b_addr="b_addr"
b_data="b_data"
a_q="a_q"
b_q="b_q"
""")
    update_project_lock(manifest)
    return manifest, tmp_path / "src/top.zhl"


def test_locked_512x32_native_and_rtl(tmp_path):
    manifest, src = setup(tmp_path)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    assert (
        ProjectManifest.parse(ws.manifest.render()).to_data() == ws.manifest.to_data()
    )
    assert ProjectLock.parse(ws.lock.render()).to_data() == ws.lock.to_data()
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    contract = result.ir.children[0].external_contract
    with pytest.raises(ExternalMappingError, match="priority"):
        replace(mappings[0], memory_write_priority=()).validate(
            contract, backend="direct_systemverilog"
        )
    with pytest.raises(ExternalMappingError, match="priority"):
        replace(mappings[0], memory_write_priority=("b", "a")).validate(
            contract, backend="direct_systemverilog"
        )
    with sim.load(
        src, top="Top", engine="native", project=manifest, profile="asic"
    ) as d:
        d.reset("rst", asserted=True)
        d.edge("clk")
        d.reset("rst", asserted=False)

        def cycle(**kw):
            state = {
                "a_re": 0,
                "a_we": 0,
                "a_addr": 0,
                "a_data": 0,
                "b_re": 0,
                "b_we": 0,
                "b_addr": 0,
                "b_data": 0,
            }
            state.update(kw)
            for k, v in state.items():
                d.set(k, v)
            d.edge("clk")
            d.eval()
            return d.get("a_q"), d.get("b_q")

        assert cycle(a_re=1, b_re=1, a_addr=511, b_addr=511) == (6, 6)
        assert cycle(
            a_re=1, b_re=1, a_we=1, b_we=1, a_addr=511, b_addr=511, a_data=17, b_data=99
        ) == (6, 6)
        assert cycle(a_re=1, b_re=1, a_addr=511, b_addr=511) == (17, 17)
        assert cycle(a_we=1, b_we=1, a_addr=510, b_addr=511, a_data=21, b_data=37) == (
            17,
            17,
        )
        assert cycle(a_re=1, b_re=1, a_addr=510, b_addr=511) == (21, 37)
        d.reset("rst", asserted=True)
        d.edge("clk")
        d.eval()
        assert (d.get("a_q"), d.get("b_q")) == (0, 0)
        d.reset("rst", asserted=False)
        assert cycle(a_re=1, b_re=1, a_addr=510, b_addr=511) == (21, 37)
    rtl = tmp_path / "out.sv"
    rtl.write_text(emit(result.ir, external_mappings=mappings))
    bench = tmp_path / "tb.sv"
    bench.write_text("""module tb;
reg clk=0,rst=1,a_re=0,a_we=0,b_re=0,b_we=0;reg [8:0] a_addr=0,b_addr=0;reg [31:0] a_data=0,b_data=0;wire [31:0] a_q,b_q;Top dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst=0;a_re=1;b_re=1;a_addr=511;b_addr=511;tick();if(a_q!==6||b_q!==6)$fatal;
@(negedge clk);a_we=1;b_we=1;a_data=17;b_data=99;tick();if(a_q!==6||b_q!==6)$fatal;
@(negedge clk);a_we=0;b_we=0;tick();if(a_q!==17||b_q!==17)$fatal;
@(negedge clk);a_re=0;b_re=0;a_we=1;b_we=1;a_addr=510;a_data=21;b_data=37;tick();if(a_q!==17||b_q!==17)$fatal;
@(negedge clk);a_re=1;b_re=1;a_we=0;b_we=0;tick();if(a_q!==21||b_q!==37)$fatal;
@(negedge clk);rst=1;tick();if(a_q!==0||b_q!==0)$fatal;
@(negedge clk);rst=0;tick();if(a_q!==21||b_q!==37)$fatal;$finish;end endmodule""")
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus unavailable")
    image = tmp_path / "tb"
    subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run(["vvp", str(image)], check=True, timeout=30)
    manifest.write_text(manifest.read_text().replace('["a", "b"]', '["b", "a"]'))
    update_project_lock(manifest)
    with pytest.raises(ExternalMappingError, match="priority"):
        sim.load(src, top="Top", engine="native", project=manifest, profile="asic")


def test_unsupported_dual_collision_rejected():
    from zlang.semantic.errors import SemanticError

    for mode in ("new", "no_change"):
        with pytest.raises(SemanticError, match="requires old collision"):
            compile_source(
                source.replace("collision old", "collision " + mode), top="Top"
            )


def test_dual_rtl_bounded_equivalence_and_priority_mutation(tmp_path):
    yosys = shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys unavailable")
    manifest, src = setup(tmp_path)
    src.write_text(
        src.read_text().replace("u9", "u2").replace("mem<u32,512>", "mem<u32,4>")
    )
    macro = tmp_path / "rtl/macro.sv"
    macro.write_text(
        macro.read_text()
        .replace("[8:0]", "[1:0]")
        .replace("[0:511]", "[0:3]")
        .replace("i<512", "i<4")
    )
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    dut = tmp_path / "dut.sv"
    dut.write_text(
        emit(
            result.ir,
            external_mappings=load_profile_external_mappings(
                ws.manifest, ws.lock, "asic", result.ir
            ),
        )
    )
    model = tmp_path / "model.sv"
    model.write_text(emit(compile_file(src, top="Model").ir))
    miter = tmp_path / "miter.sv"
    miter.write_text("""module Miter(input clk,rst,a_re,a_we,b_re,b_we,input [1:0] a_addr,b_addr,input [31:0] a_data,b_data);
wire [31:0] a_q,b_q,ra,rb;
Top dut(.*);Model reference(.clk(clk),.rst(rst),.a_re(a_re),.a_we(a_we),.b_re(b_re),.b_we(b_we),.a_addr(a_addr),.b_addr(b_addr),.a_data(a_data),.b_data(b_data),.a_q(ra),.b_q(rb));
always @(posedge clk) if(!rst) begin assert(a_q==ra);assert(b_q==rb);end endmodule""")

    def run(candidate):
        command = f"read_verilog -formal -sv {model} {candidate} {miter}; prep -top Miter -flatten; async2sync; memory_map; opt; sat -seq 8 -set-at 1 rst 1 -prove-asserts -verify"
        return subprocess.run(
            [yosys, "-Q", "-T", "-p", command],
            capture_output=True,
            text=True,
            timeout=30,
        )

    clean = run(dut)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    mutant = tmp_path / "mutant.sv"
    before = "if(b_we && !(a_we && a_addr==b_addr))mem[b_addr]<=b_data;\n  if(a_we)mem[a_addr]<=a_data;"
    after = "if(a_we && !(b_we && a_addr==b_addr))mem[a_addr]<=a_data;\n  if(b_we)mem[b_addr]<=b_data;"
    assert before in dut.read_text()
    mutant.write_text(dut.read_text().replace(before, after))
    killed = run(mutant)
    assert killed.returncode != 0
    assert "model found: FAIL" in killed.stdout


def test_dual_four_state_write_and_other_port_isolation(tmp_path):
    manifest, src = setup(tmp_path)
    with sim.load(
        src,
        top="Top",
        engine="native",
        logic_state=True,
        project=manifest,
        profile="asic",
    ) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        for name, value in {
            "a_re": 0,
            "a_we": 1,
            "a_addr": 3,
            "b_re": 1,
            "b_we": 0,
            "b_addr": 4,
            "b_data": 0,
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

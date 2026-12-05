import shutil
from dataclasses import replace
import subprocess
import pytest
from zlang import sim
from zlang.compiler import compile_file
from zlang.backend.external import ExternalMappingError, load_profile_external_mappings
from zlang.backend.systemverilog import emit
from zlang.backend.systemverilog.errors import SystemVerilogEmissionError
from zlang.simulation_external import (
    ExternalModelSimulationLoweringError,
    lower_external_model,
)
from zlang.workspace import WorkspaceError, load_project_workspace, update_project_lock
from zlang.project import ProjectManifest, ProjectLock
from zlang.opt.module_lowering import lower

SOURCE = """interface Pins {
 clock clk
 async reset rst_n @clk { polarity active_low release externally_synchronized }
 in read,write:bit in address:u2 in data:u8 out q:u8
 timing { latency 1 ii 1 }
}
module Model:Pins {
 memory mem:mem<u8,4> @clk {
  read_write_port a init 6 read_latency 1 collision old
  reset { contents preserve read_data clear }
 }
 mem.a.read_enable=read mem.a.write_enable=write mem.a.address=address mem.a.write_data=data
 q=mem.a.read_data
}
extern module Leaf:Pins { model Model }
module Top {
 clock clk
 async reset rst_n @clk { polarity active_low release externally_synchronized }
 in read,write:bit in address:u2 in data:u8 out q:u8
 d:Leaf {read write address data} q=d.q
}
"""


@pytest.mark.parametrize(
    ("policy", "collide"), [("old", 6), ("new", 20), ("no_change", 9)]
)
def test_full(tmp_path, policy, collide):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "rtl").mkdir()
    source = root / "src/top.zhl"
    source.write_text(SOURCE.replace("collision old", "collision " + policy))
    macro = root / "rtl/ram.sv"
    expression = {
        "old": "mem[ADDR]",
        "new": "(WR ? DIN : mem[ADDR])",
        "no_change": "mem[ADDR]",
    }[policy]
    guard = "RD && !WR" if policy == "no_change" else "RD"
    macro.write_text(f"""module PhysicalRam(input CLK,input RESETN,input RD,input WR,input [1:0] ADDR,input [7:0] DIN,output reg [7:0] DOUT);
 reg [7:0] mem [0:3]; integer i; initial for(i=0;i<4;i=i+1)mem[i]=6;
 always @(posedge CLK or negedge RESETN) begin if(!RESETN)DOUT<=0;else begin if(WR)mem[ADDR]<=DIN; if({guard})DOUT<={expression};end end endmodule""")
    manifest = root / "zlang.toml"
    manifest.write_text(
        """schema=1
[project]
name="example.stateful"
version="1"
source-root="src"
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["ram"]
[external-mappings.ram]
logical-module="Leaf"
backend="systemverilog"
physical-module="PhysicalRam"
memory-collision="POLICY"
sources=["rtl/ram.sv"]
[external-mappings.ram.ports]
clk="CLK"
rst_n="RESETN"
read="RD"
write="WR"
address="ADDR"
data="DIN"
q="DOUT"
""".replace("POLICY", policy)
    )
    update_project_lock(manifest)
    result = compile_file(source, top="Top", project=manifest, profile="asic")
    child = result.ir.children[0]
    assert child.external_contract.model_callee_identity.startswith("state:")
    with sim.load(
        source, top="Top", engine="native", project=manifest, profile="asic"
    ) as dut:
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.reset("rst_n", asserted=False)
        for k, v in {"read": 0, "write": 1, "address": 1, "data": 9}.items():
            dut.set(k, v)
        dut.edge("clk")
        dut.set("write", 0)
        dut.set("read", 1)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 9
        dut.set("address", 2)
        dut.set("write", 1)
        dut.set("data", 20)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == collide
        dut.set("write", 0)
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 0
        dut.reset("rst_n", asserted=False)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 20
    ws = load_project_workspace(source, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    assert (
        ProjectManifest.parse(ws.manifest.render()).to_data() == ws.manifest.to_data()
    )
    assert ProjectLock.parse(ws.lock.render()).to_data() == ws.lock.to_data()
    with pytest.raises(ExternalMappingError, match="collision policy"):
        replace(mappings[0], memory_collision=None).validate(
            child.external_contract, backend="direct_systemverilog"
        )
    with pytest.raises(ExternalMappingError, match="collision policy"):
        replace(
            mappings[0], memory_collision="new" if policy != "new" else "old"
        ).validate(child.external_contract, backend="direct_systemverilog")
    rtl = tmp_path / "out.sv"
    rtl.write_text(emit(result.ir, external_mappings=mappings))
    bench = tmp_path / "tb.sv"
    bench.write_text(
        """module tb;
reg clk=0,rst_n=1,read=0,write=0;reg [1:0] address=0;reg [7:0] data=0;wire [7:0] q;
Top dut(.*);always #5 clk=~clk;task tick;begin @(posedge clk);#1;end endtask
initial begin rst_n=0;#1;if(q!==0)$fatal;@(negedge clk);rst_n=1;write=1;address=1;data=9;tick();
@(negedge clk);write=0;read=1;tick();if(q!==9)$fatal;
@(negedge clk);address=2;write=1;data=20;tick();if(q!==EXPECTED)$fatal;
@(negedge clk);write=0;rst_n=0;#1;if(q!==0)$fatal;rst_n=1;tick();if(q!==20)$fatal;$finish;end
endmodule""".replace("EXPECTED", str(collide))
    )
    iverilog, vvp = shutil.which("iverilog"), shutil.which("vvp")
    if not iverilog or not vvp:
        pytest.skip("Icarus tools unavailable")
    image = tmp_path / "tb"
    subprocess.run(
        [iverilog, "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run([vvp, str(image)], check=True, timeout=30)
    memory = child.memories[0]
    mutated = replace(child, memories=(replace(memory, depth=8),))
    with pytest.raises(ValueError, match="stateful external model identity mismatch"):
        lower(mutated)
    with pytest.raises(ExternalModelSimulationLoweringError, match="identity mismatch"):
        lower_external_model(mutated)
    with pytest.raises(SystemVerilogEmissionError, match="identity mismatch"):
        emit(replace(result.ir, children=(mutated,)), external_mappings=mappings)
    manifest.write_text(
        manifest.read_text().replace(
            'memory-collision="' + policy + '"',
            'memory-collision="' + ("new" if policy != "new" else "old") + '"',
        )
    )
    with pytest.raises(WorkspaceError, match="dirty|match"):
        load_project_workspace(source, project=manifest)
    update_project_lock(manifest)
    changed = load_project_workspace(source, project=manifest)
    with pytest.raises(ExternalMappingError, match="collision policy"):
        load_profile_external_mappings(
            changed.manifest, changed.lock, "asic", result.ir
        )
    with pytest.raises(ExternalMappingError, match="collision policy"):
        sim.load(source, top="Top", engine="native", project=manifest, profile="asic")


def test_four_state_writes_resolve_uninitialized_to_unknown(tmp_path):
    source = tmp_path / "top.zhl"
    source.write_text(SOURCE)
    with sim.load(source, top="Top", engine="native", logic_state=True) as dut:
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.reset("rst_n", asserted=False)
        for k, v in {"read": 0, "write": 1, "address": 1}.items():
            dut.set(k, v)
        dut.set_logic("data", "10XX01UU")
        dut.edge("clk")
        dut.set("write", 0)
        dut.set("read", 1)
        dut.edge("clk")
        dut.eval()
        assert dut.get_logic("q").to_bits() == "10xx01xx"


def test_invalid_or_stateful_model_shapes_fail_closed(tmp_path):
    from zlang.compiler import compile_source
    from zlang.semantic import SemanticError

    cases = [
        SOURCE.replace("read_latency 1", "read_latency 0"),
        SOURCE.replace("contents preserve", "contents clear"),
        SOURCE.replace("read_data clear", "read_data preserve"),
        SOURCE.replace("q=mem.a.read_data", "q=data"),
        SOURCE.replace("module Model:Pins {", "module Model:Pins { reg extra:u8 = 0"),
        SOURCE.replace("model Model", "model Missing"),
        SOURCE.replace("timing { latency 1 ii 1 }", "timing { latency 2 ii 1 }"),
    ]
    for source in cases:
        with pytest.raises(SemanticError):
            compile_source(source, top="Top")


def test_stateful_identity_tracks_model_and_selected_stage():
    from zlang.compiler import compile_source
    from zlang.opt.ir import OptimizationStage
    from zlang.opt.module_restoration import restore

    first = compile_source(SOURCE, top="Top").ir.children[0]
    changed = compile_source(SOURCE.replace("init 6", "init 7"), top="Top").ir.children[
        0
    ]
    assert (
        first.external_contract.semantic_identity
        != changed.external_contract.semantic_identity
    )
    assert first.external_contract.source_origin is not None
    canonical = lower(first)
    assert restore(canonical).external_contract == first.external_contract
    replace(canonical, stage=OptimizationStage.SELECTED_ARCHITECTURE)
    lower(first, stage=OptimizationStage.SELECTED_ARCHITECTURE)
    with pytest.raises(ValueError, match="stateful external model"):
        replace(canonical, memories=())


def test_two_instances_have_independent_memories(tmp_path):
    source = SOURCE.replace(
        "in read,write:bit in address:u2 in data:u8 out q:u8\n d:Leaf",
        "in read,write,write2:bit in address:u2 in data,data2:u8 out q,qe:u8\n d:Leaf",
    ).replace(
        "d:Leaf {read write address data} q=d.q",
        "d:Leaf {read write address data} e:Leaf {read=read write=write2 address=address data=data2} q=d.q qe=e.q",
    )
    path = tmp_path / "dual.zhl"
    path.write_text(source)
    with sim.load(path, top="Top", engine="native") as d:
        d.reset("rst_n", asserted=True)
        d.edge("clk")
        d.reset("rst_n", asserted=False)
        for k, v in {
            "read": 0,
            "write": 1,
            "write2": 0,
            "address": 1,
            "data": 33,
            "data2": 44,
        }.items():
            d.set(k, v)
        d.edge("clk")
        d.set("write", 0)
        d.set("read", 1)
        d.edge("clk")
        d.eval()
        assert (d.get("q"), d.get("qe")) == (33, 6)


def test_model_edit_invalidates_simulation_workspace(tmp_path):
    path = tmp_path / "top.zhl"
    path.write_text(SOURCE)
    with sim.load(path, top="Top", engine="native") as dut:
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.reset("rst_n", asserted=False)
        dut.set("read", 1)
        dut.set("write", 0)
        dut.set("address", 1)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 6
    path.write_text(SOURCE.replace("init 6", "init 7"))
    with sim.load(path, top="Top", engine="native") as dut:
        dut.reset("rst_n", asserted=True)
        dut.edge("clk")
        dut.reset("rst_n", asserted=False)
        dut.set("read", 1)
        dut.set("write", 0)
        dut.set("address", 1)
        dut.edge("clk")
        dut.eval()
        assert dut.get("q") == 7


def test_standalone_memory_model_and_reject_two_ports(tmp_path):
    from zlang.compiler import compile_source
    from zlang.semantic import SemanticError

    model = compile_source(SOURCE, top="Model").ir
    assert model.timing_contract.latency == 1
    assert model.output_timings[0].timing.knowledge.value == "unknown"
    two_port = (
        SOURCE.replace(
            "read_write_port a init", "read_write_port a\n read_write_port b\n init"
        )
        .replace("collision old", "collision old\n write_priority a > b")
        .replace(
            "q=mem.a.read_data",
            "mem.b.read_enable=read mem.b.write_enable=write "
            "mem.b.address=address mem.b.write_data=data\n q=mem.a.read_data",
        )
    )
    with pytest.raises(SemanticError, match="one output per memory port"):
        compile_source(two_port, top="Top")


def test_user_memory_retargets_locked_profiles_with_distinct_physical_abis(tmp_path):
    """The same semantic RAM can select different user-supplied HDL wrappers."""
    from zlang.workspace import WorkspaceError

    root = tmp_path / "user-project"
    (root / "src").mkdir(parents=True)
    (root / "rtl").mkdir()
    source = root / "src" / "top.zhl"
    source.write_text(SOURCE)
    physical = """module NAME(input CLOCK,input RESET,input READ_EN,input WRITE_EN,
 input [1:0] ADDR,input [7:0] DATA,output reg [7:0] RESULT);
 reg [7:0] mem [0:3]; integer i; initial for(i=0;i<4;i=i+1)mem[i]=6;
 always @(posedge CLOCK or negedge RESET) begin
  if(!RESET) RESULT<=0;
  else begin if(WRITE_EN)mem[ADDR]<=DATA; if(READ_EN)RESULT<=mem[ADDR];end
 end endmodule
"""
    # Distinct names and pin spellings are intentionally user supplied.
    (root / "rtl/fpga.sv").write_text(physical.replace("NAME", "FpgaRam"))
    asic = (
        physical.replace("NAME", "AsicRam")
        .replace("CLOCK", "ck")
        .replace("RESET", "reset_b")
        .replace("READ_EN", "ren")
        .replace("WRITE_EN", "wen")
        .replace("ADDR", "addr")
        .replace("DATA", "din")
        .replace("RESULT", "dout")
    )
    (root / "rtl/asic.sv").write_text(asic)
    manifest = root / "zlang.toml"
    manifest.write_text("""schema=1
[project]
name="example.user_memory"
version="1"
source-root="src"
[profiles.fpga]
backend="systemverilog"
backend-mode="required"
external-mappings=["fpga_ram"]
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["asic_ram"]
[external-mappings.fpga_ram]
logical-module="Leaf"
backend="systemverilog"
physical-module="FpgaRam"
memory-collision="old"
sources=["rtl/fpga.sv"]
[external-mappings.fpga_ram.ports]
clk="CLOCK"
rst_n="RESET"
read="READ_EN"
write="WRITE_EN"
address="ADDR"
data="DATA"
q="RESULT"
[external-mappings.asic_ram]
logical-module="Leaf"
backend="systemverilog"
physical-module="AsicRam"
memory-collision="old"
sources=["rtl/asic.sv"]
[external-mappings.asic_ram.ports]
clk="ck"
rst_n="reset_b"
read="ren"
write="wen"
address="addr"
data="din"
q="dout"
""")
    update_project_lock(manifest)
    identities = []
    for profile, expected_module, other_module in (
        ("fpga", "FpgaRam", "AsicRam"),
        ("asic", "AsicRam", "FpgaRam"),
    ):
        result = compile_file(source, top="Top", project=manifest, profile=profile)
        identities.append(result.ir.children[0].external_contract.semantic_identity)
        ws = load_project_workspace(source, project=manifest)
        mappings = load_profile_external_mappings(
            ws.manifest, ws.lock, profile, result.ir
        )
        rtl = tmp_path / f"{profile}.sv"
        rtl.write_text(emit(result.ir, external_mappings=mappings))
        assert f"module {expected_module}(" in rtl.read_text()
        assert f"module {other_module}(" not in rtl.read_text()
        with sim.load(
            source, top="Top", engine="native", project=manifest, profile=profile
        ) as dut:
            dut.reset("rst_n", asserted=True)
            dut.edge("clk")
            dut.reset("rst_n", asserted=False)
            for name, value in {
                "read": 0,
                "write": 1,
                "address": 1,
                "data": 42,
            }.items():
                dut.set(name, value)
            dut.edge("clk")
            dut.set("write", 0)
            dut.set("read", 1)
            dut.edge("clk")
            dut.eval()
            assert dut.get("q") == 42
        iverilog, vvp = shutil.which("iverilog"), shutil.which("vvp")
        if not iverilog or not vvp:
            pytest.skip("Icarus tools unavailable")
        tb = tmp_path / f"{profile}_tb.sv"
        tb.write_text("""module tb;
reg clk=0,rst_n=1,read=0,write=0; reg [1:0] address=0; reg [7:0] data=0; wire [7:0] q;
Top dut(.*); always #5 clk=~clk;
initial begin rst_n=0; #1; @(negedge clk); rst_n=1; write=1; address=1; data=42;
@(negedge clk); write=0; read=1; @(posedge clk); #1; if(q!==42)$fatal; $finish; end
endmodule""")
        image = tmp_path / f"{profile}.vvp"
        subprocess.run(
            [iverilog, "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(tb)],
            check=True,
            timeout=30,
        )
        subprocess.run([vvp, str(image)], check=True, timeout=30)
    assert identities[0] == identities[1]
    original_manifest = manifest.read_text()
    manifest.write_text(
        original_manifest.replace(
            'external-mappings=["fpga_ram"]',
            'external-mappings=["fpga_ram", "asic_ram"]',
        )
    )
    update_project_lock(manifest)
    with pytest.raises(ExternalMappingError, match="multiple physical mappings"):
        sim.load(source, top="Top", engine="native", project=manifest, profile="fpga")
    manifest.write_text(original_manifest)
    update_project_lock(manifest)
    from zlang.project import ProjectManifest, ProjectModelError

    with pytest.raises(ProjectModelError, match="conflicts"):
        ProjectManifest.parse(
            original_manifest.replace(
                'logical-module="Leaf"', 'logical-module="leaf"', 1
            )
        )
    (root / "rtl/asic.sv").write_text(asic + "\n// changed after locking\n")
    with pytest.raises((WorkspaceError, ExternalMappingError)):
        sim.load(source, top="Top", engine="native", project=manifest, profile="asic")

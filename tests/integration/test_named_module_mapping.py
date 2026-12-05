import shutil
import subprocess
import pytest
from zlang import sim
from zlang.backend.external import (
    ExternalMappingError,
    load_profile_external_mappings,
    ordinary_module_contract,
)
from zlang.backend.systemverilog import emit
from zlang.compiler import compile_file
from zlang.workspace import load_project_workspace, update_project_lock

SOURCE = """interface CounterPins { clock clk reset rst @clk in en:bit out q:u8 }
module Counter:CounterPins { reg count:u8=0 count <- mux(en, truncate<8>(count + 1), count) q=count }
module Top { clock clk reset rst @clk in a,b:bit out qa,qb:u8 x:Counter { en=a } y:Counter { en=b } qa=x.q qb=y.q }
"""
HDL = """module PhysicalCounter(input clk,rst,en,output reg [7:0] q); always @(posedge clk) if(rst)q<=0;else if(en)q<=q+1;endmodule"""
MANIFEST = """schema=1
[project]
name="example.counter"
version="1"
source-root="src"
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["counter"]
[external-mappings.counter]
logical-module="Counter"
backend="systemverilog"
physical-module="PhysicalCounter"
sources=["rtl/counter.sv"]
[external-mappings.counter.ports]
clk="clk"
rst="rst"
en="en"
q="q"
"""


def setup_project(root):
    (root / "src").mkdir()
    (root / "rtl").mkdir()
    src = root / "src/top.zhl"
    src.write_text(SOURCE)
    (root / "rtl/counter.sv").write_text(HDL)
    manifest = root / "zlang.toml"
    manifest.write_text(MANIFEST)
    update_project_lock(manifest)
    semantic = compile_file(src, top="Top", project=manifest)
    model_id = ordinary_module_contract(semantic.ir.children[0]).model_callee_identity
    manifest.write_text(
        MANIFEST.replace(
            'physical-module="PhysicalCounter"',
            f'physical-module="PhysicalCounter"\nmodel-identity="{model_id}"',
        )
    )
    update_project_lock(manifest)
    return src, manifest


def test_named_stateful_two_instances_native_and_rtl(tmp_path):
    src, manifest = setup_project(tmp_path)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    from zlang.project import ProjectManifest, ProjectLock

    assert (
        ProjectManifest.parse(ws.manifest.render()).to_data() == ws.manifest.to_data()
    )
    assert ProjectLock.parse(ws.lock.render()).to_data() == ws.lock.to_data()
    from zlang.backend.systemverilog import emit_target_artifact

    assert (
        result.implementation_graph.architecture_template_identity
        == "project.mapped_modules.v1"
    )
    assert len(result.implementation_graph.resources) == 2
    assert (
        result.backend_implementation_plans.plan_for("systemverilog").graph
        == result.implementation_graph
    )
    artifact = emit_target_artifact(
        result.ir, result.implementation_graph, external_mappings=mappings
    )
    assert (
        artifact.implementation.graph_identity == result.implementation_graph.identity
    )
    assert dict(artifact.implementation.emitted_resource_counts) == {
        "PhysicalCounter": 2
    }
    from zlang.backend.manifest import BackendArtifact

    decoded = BackendArtifact.from_json(artifact.to_json())
    assert decoded.implementation.graph_identity == result.implementation_graph.identity
    assert dict(decoded.implementation.emitted_resource_counts) == {
        "PhysicalCounter": 2
    }
    from dataclasses import replace
    from zlang.backend.systemverilog.errors import SystemVerilogEmissionError

    changed_ports = tuple(
        (left, "other" if left == "en" else right)
        for left, right in mappings[0].port_map
    )
    with pytest.raises(SystemVerilogEmissionError, match="stale physical ports"):
        emit_target_artifact(
            result.ir,
            result.implementation_graph,
            external_mappings=(replace(mappings[0], port_map=changed_ports),),
        )
    assert all(
        dict(node.configuration)["qualification"] == "unverified"
        for node in result.implementation_graph.resources
    )
    with sim.load(
        src, top="Top", engine="native", project=manifest, profile="asic"
    ) as d:
        d.reset("rst", asserted=True)
        d.edge("clk")
        d.reset("rst", asserted=False)
        d.set("a", 1)
        d.set("b", 0)
        d.edge("clk")
        d.eval()
        assert (d.get("qa"), d.get("qb")) == (1, 0)
        d.set("a", 0)
        d.set("b", 1)
        d.edge("clk")
        d.eval()
        assert (d.get("qa"), d.get("qb")) == (1, 1)
    rtl = tmp_path / "out.sv"
    rtl.write_text(emit(result.ir, external_mappings=mappings))
    assert "PhysicalCounter external_impl" in rtl.read_text()
    bench = tmp_path / "tb.sv"
    bench.write_text("""module tb;reg clk=0,rst=1,a=0,b=0;wire [7:0] qa,qb;Top dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst=0;a=1;tick();if(qa!==1||qb!==0)$fatal;
@(negedge clk);a=0;b=1;tick();if(qa!==1||qb!==1)$fatal;$finish;end endmodule""")
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus unavailable")
    image = tmp_path / "tb"
    subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run(["vvp", str(image)], check=True, timeout=30)
    src.write_text(SOURCE.replace("x:Counter { en=a }", "x:Counter { en=b }"))
    changed_parent = compile_file(src, top="Top", project=manifest)
    with pytest.raises(SystemVerilogEmissionError, match="stale semantic region"):
        emit_target_artifact(
            changed_parent.ir, result.implementation_graph, external_mappings=mappings
        )
    src.write_text(SOURCE.replace("count + 1", "count + 2"))
    with pytest.raises(ExternalMappingError, match="identity missing or stale"):
        sim.load(src, top="Top", engine="native", project=manifest, profile="asic")


def test_missing_or_wrong_model_identity_is_rejected(tmp_path):
    src, manifest = setup_project(tmp_path)
    text = manifest.read_text()
    manifest.write_text(
        "\n".join(
            line for line in text.splitlines() if not line.startswith("model-identity=")
        )
        + "\n"
    )
    update_project_lock(manifest)
    with pytest.raises(ExternalMappingError, match="identity missing or stale"):
        sim.load(src, top="Top", engine="native", project=manifest, profile="asic")


def test_named_stateful_actual_rtl_against_independent_reference(tmp_path):
    yosys = shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys unavailable")
    src, manifest = setup_project(tmp_path)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    rtl = tmp_path / "dut.sv"
    rtl.write_text(emit(result.ir, external_mappings=mappings))
    miter = tmp_path / "miter.sv"
    miter.write_text("""module Miter(input clk,rst,a,b);
wire [7:0] qa,qb;reg [7:0] ra,rb;Top dut(.*);
always @(posedge clk) begin
if(rst)begin ra<=0;rb<=0;end else begin if(a)ra<=ra+1;if(b)rb<=rb+1; assert(qa==ra);assert(qb==rb);end
end endmodule""")

    def run(candidate):
        command = f"read_verilog -formal -sv {candidate} {miter}; prep -top Miter -flatten; async2sync; opt; sat -seq 8 -set-at 1 rst 1 -prove-asserts -verify"
        return subprocess.run(
            [yosys, "-Q", "-T", "-p", command],
            capture_output=True,
            text=True,
            timeout=30,
        )

    clean = run(rtl)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    mutant = tmp_path / "mutant.sv"
    before = "else if(en)q<=q+1"
    assert before in rtl.read_text()
    mutant.write_text(rtl.read_text().replace(before, "else if(en)q<=q+2"))
    killed = run(mutant)
    assert killed.returncode != 0 and "model found: FAIL" in killed.stdout


def test_source_map_is_rejected_for_mapped_ordinary_module(tmp_path):
    from zlang.backend.systemverilog.emitter import emit_artifact_with_source_map
    from zlang.backend.systemverilog.errors import SystemVerilogEmissionError

    src, manifest = setup_project(tmp_path)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    with pytest.raises(SystemVerilogEmissionError, match="source maps"):
        emit_artifact_with_source_map(result.ir, external_mappings=mappings)


def test_changed_hdl_is_rejected(tmp_path):
    src, manifest = setup_project(tmp_path)
    (tmp_path / "rtl/counter.sv").write_text(HDL + "\n// changed\n")
    with pytest.raises((ExternalMappingError, ValueError)):
        sim.load(src, top="Top", engine="native", project=manifest, profile="asic")


def test_explicit_generic_mode_keeps_original_module(tmp_path):
    from zlang.backend.systemverilog import emit

    src, manifest = setup_project(tmp_path)
    manifest.write_text(
        manifest.read_text().replace(
            "[profiles.asic]", '[profiles.asic]\narchitecture-mode="generic"'
        )
    )
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    assert result.implementation_graph.is_generic
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    assert mappings == ()
    assert "PhysicalCounter" not in emit(result.ir, external_mappings=mappings)


def test_named_unsigned_multiplier_native_and_physical_rtl(tmp_path):
    from zlang.backend.systemverilog import emit_target_artifact

    source = """interface MultPins { in a,b:u8 out y:u16 }
module Mult:MultPins { y=a*b }
module Top { in a,b:u8 out y:u16 m:Mult { a b } y=m.y }
"""
    physical = """module PhysicalMultiply(input [7:0] a,b,output [15:0] y);assign y=a*b;endmodule"""
    (tmp_path / "src").mkdir()
    (tmp_path / "rtl").mkdir()
    src = tmp_path / "src/top.zhl"
    src.write_text(source)
    (tmp_path / "rtl/mul.sv").write_text(physical)
    manifest = tmp_path / "zlang.toml"
    manifest.write_text("""schema=1
[project]
name="example.multiply"
version="1"
source-root="src"
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["mul"]
[external-mappings.mul]
logical-module="Mult"
backend="systemverilog"
physical-module="PhysicalMultiply"
sources=["rtl/mul.sv"]
[external-mappings.mul.ports]
a="a"
b="b"
y="y"
""")
    update_project_lock(manifest)
    generic = compile_file(src, top="Top", project=manifest)
    model_id = ordinary_module_contract(generic.ir.children[0]).model_callee_identity
    manifest.write_text(
        manifest.read_text().replace(
            'physical-module="PhysicalMultiply"',
            f'physical-module="PhysicalMultiply"\nmodel-identity="{model_id}"',
        )
    )
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    artifact = emit_target_artifact(
        result.ir, result.implementation_graph, external_mappings=mappings
    )
    assert dict(artifact.implementation.emitted_resource_counts) == {
        "PhysicalMultiply": 1
    }
    with sim.load(
        src, top="Top", engine="native", project=manifest, profile="asic"
    ) as dut:
        for a, b in ((0, 255), (255, 255), (128, 3), (17, 19)):
            dut.set("a", a)
            dut.set("b", b)
            dut.eval()
            assert dut.get("y") == a * b
    iverilog, vvp = shutil.which("iverilog"), shutil.which("vvp")
    if not iverilog or not vvp:
        pytest.skip("Icarus unavailable")
    rtl = tmp_path / "rtl.sv"
    rtl.write_text(artifact.text)
    bench = tmp_path / "mul_tb.sv"
    bench.write_text("""module tb;reg [7:0] a,b;wire [15:0] y;Top dut(.*);initial begin
 a=255;b=255;#1;if(y!==65025)$fatal;a=128;b=3;#1;if(y!==384)$fatal;
 a=17;b=19;#1;if(y!==323)$fatal;$finish;end endmodule""")
    image = tmp_path / "mul.vvp"
    subprocess.run(
        [iverilog, "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run([vvp, str(image)], check=True, timeout=30)
    yosys = shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys unavailable")
    miter = tmp_path / "miter.sv"
    miter.write_text(
        """module Miter(input [7:0] a,b);wire [15:0] y; Top dut(.*);always @* assert(y == a*b);endmodule"""
    )
    command = f"read_verilog -formal -sv {rtl} {miter}; prep -top Miter -flatten; opt; chformal -lower; sat -prove-asserts -verify"
    run = subprocess.run(
        [yosys, "-Q", "-T", "-p", command], capture_output=True, text=True, timeout=30
    )
    assert run.returncode == 0, run.stdout + run.stderr
    mutant = tmp_path / "mutant.sv"
    assert "assign y=a*b" in artifact.text
    mutant.write_text(artifact.text.replace("assign y=a*b", "assign y=a+b"))
    command = f"read_verilog -formal -sv {mutant} {miter}; prep -top Miter -flatten; opt; chformal -lower; sat -prove-asserts -verify"
    run = subprocess.run(
        [yosys, "-Q", "-T", "-p", command], capture_output=True, text=True, timeout=30
    )
    assert run.returncode != 0 and "model found: FAIL" in run.stdout


def test_named_ram_module_maps_to_user_macro(tmp_path):
    from zlang.backend.systemverilog import emit_target_artifact

    RAM_SOURCE = "interface Pins {\n clock clk reset rst @clk\n in a_re,a_we:bit in a_addr:u8 in a_data:u32\n in b_re:bit in b_addr:u8 out a_q,b_q:u32\n timing { latency 1 ii 1 }\n}\nmodule Model:Pins {\n memory table:mem<u32,256> @clk {\n  read_write_port a read_port b init 6 read_latency 1 collision old\n  reset { contents preserve read_data clear }\n }\n table.a.read_enable=a_re table.a.write_enable=a_we table.a.address=a_addr table.a.write_data=a_data\n table.b.read_enable=b_re table.b.address=b_addr\n a_q=table.a.read_data b_q=table.b.read_data\n}\nextern module Leaf:Pins { model Model }\nmodule Top {\n clock clk reset rst @clk\n in a_re,a_we:bit in a_addr:u8 in a_data:u32\n in b_re:bit in b_addr:u8 out a_q,b_q:u32\n d:Leaf { a_re a_we a_addr a_data b_re b_addr }\n a_q=d.a_q b_q=d.b_q\n}"
    RAM_MACRO = "module Macro(input clk,rst,a_re,a_we,b_re,input [7:0] a_addr,b_addr,input [31:0] a_data,output reg [31:0] a_q,b_q);\nreg [31:0] mem[0:255];integer i;initial for(i=0;i<256;i=i+1)mem[i]=6;\nalways @(posedge clk) begin if(rst)begin a_q<=0;b_q<=0;end else begin\n if(a_re)a_q<=mem[a_addr]; if(b_re)b_q<=mem[b_addr]; if(a_we)mem[a_addr]<=a_data;\nend end endmodule"

    source = RAM_SOURCE.replace("extern module Leaf:Pins { model Model }", "").replace(
        "d:Leaf {", "d:Model {"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "rtl").mkdir()
    src = tmp_path / "src/top.zhl"
    src.write_text(source)
    (tmp_path / "rtl/ram.sv").write_text(RAM_MACRO)
    manifest = tmp_path / "zlang.toml"
    manifest.write_text("""schema=1
[project]
name="example.memory"
version="1"
source-root="src"
[profiles.asic]
backend="systemverilog"
backend-mode="required"
external-mappings=["ram"]
[external-mappings.ram]
logical-module="Model"
backend="systemverilog"
physical-module="Macro"
sources=["rtl/ram.sv"]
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
    generic = compile_file(src, top="Top", project=manifest)
    model_id = ordinary_module_contract(generic.ir.children[0]).model_callee_identity
    manifest.write_text(
        manifest.read_text().replace(
            'physical-module="Macro"',
            f'physical-module="Macro"\nmodel-identity="{model_id}"',
        )
    )
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    artifact = emit_target_artifact(
        result.ir, result.implementation_graph, external_mappings=mappings
    )
    assert dict(artifact.implementation.emitted_resource_counts) == {"Macro": 1}
    with sim.load(
        src, top="Top", engine="native", project=manifest, profile="asic"
    ) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        for name, value in {
            "a_re": 1,
            "a_we": 1,
            "a_addr": 255,
            "a_data": 42,
            "b_re": 1,
            "b_addr": 255,
        }.items():
            dut.set(name, value)
        dut.edge("clk")
        dut.eval()
        assert (dut.get("a_q"), dut.get("b_q")) == (6, 6)
        dut.set("a_we", 0)
        dut.edge("clk")
        dut.eval()
        assert (dut.get("a_q"), dut.get("b_q")) == (42, 42)
    iverilog, vvp = shutil.which("iverilog"), shutil.which("vvp")
    if not iverilog or not vvp:
        pytest.skip("Icarus unavailable")
    rtl = tmp_path / "ram.sv"
    rtl.write_text(artifact.text)
    bench = tmp_path / "tb.sv"
    bench.write_text("""module tb;reg clk=0,rst=1,a_re=1,a_we=0,b_re=1;reg [7:0] a_addr=255,b_addr=255;reg [31:0] a_data=42;wire [31:0] a_q,b_q;Top dut(.*);always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin tick();@(negedge clk);rst=0;a_we=1;tick();if(a_q!==6||b_q!==6)$fatal;
@(negedge clk);a_we=0;tick();if(a_q!==42||b_q!==42)$fatal;$finish;end endmodule""")
    image = tmp_path / "ram.vvp"
    subprocess.run(
        [iverilog, "-g2012", "-s", "tb", "-o", str(image), str(rtl), str(bench)],
        check=True,
        timeout=30,
    )
    subprocess.run([vvp, str(image)], check=True, timeout=30)


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ('formal-policy="required_proven"', "required formal (policy|proof)"),
        ('formal-policy="required_bmc"', "required formal (policy|proof)"),
        ('evidence-policy="measured_required"', "measured-required policy"),
    ],
)
def test_unverified_mapping_rejects_mandatory_evidence(tmp_path, setting, message):
    src, manifest = setup_project(tmp_path)
    manifest.write_text(
        manifest.read_text().replace("[profiles.asic]", "[profiles.asic]\n" + setting)
    )
    update_project_lock(manifest)
    with pytest.raises(ValueError, match=message):
        compile_file(src, top="Top", project=manifest, profile="asic")


def test_mapping_modes_selected_generic_and_fallback(tmp_path):
    from zlang.backend.external import ordinary_module_model_identity
    from zlang.implementation_plans import BackendPlanStatus

    src, manifest = setup_project(tmp_path)
    selected_text = manifest.read_text()
    manifest.write_text(
        selected_text.replace(
            "[profiles.asic]", '[profiles.asic]\nmapping-mode="preferred"'
        )
    )
    update_project_lock(manifest)
    selected = compile_file(src, top="Top", project=manifest, profile="asic")
    assert selected.implementation_graph.selection_policy == "preferred"
    assert not selected.implementation_graph.is_generic
    assert (
        selected.backend_implementation_plans.plan_for("systemverilog").status
        is BackendPlanStatus.SELECTED
    )

    manifest.write_text(
        selected_text.replace(
            "[profiles.asic]", '[profiles.asic]\nmapping-mode="generic"'
        )
    )
    update_project_lock(manifest)
    generic = compile_file(src, top="Top", project=manifest, profile="asic")
    assert generic.implementation_graph.is_generic
    ws = load_project_workspace(src, project=manifest)
    assert (
        load_profile_external_mappings(ws.manifest, ws.lock, "asic", generic.ir) == ()
    )
    assert "PhysicalCounter" not in emit(generic.ir)

    plain = SOURCE.replace(
        "interface CounterPins { clock clk reset rst @clk in en:bit out q:u8 }\nmodule Counter:CounterPins {",
        "module Counter { clock clk reset rst @clk in en:bit out q:u8",
    )
    src.write_text(plain)
    manifest.write_text(selected_text)
    update_project_lock(manifest)
    unselected = compile_file(src, top="Top", project=manifest)
    model_id = ordinary_module_model_identity(unselected.ir.children[0])
    lines = [
        'model-identity="' + model_id + '"'
        if line.startswith("model-identity=")
        else line
        for line in selected_text.splitlines()
    ]
    pinned = "\n".join(lines) + "\n"
    manifest.write_text(
        pinned.replace("[profiles.asic]", '[profiles.asic]\nmapping-mode="preferred"')
    )
    update_project_lock(manifest)
    fallback = compile_file(src, top="Top", project=manifest, profile="asic")
    assert fallback.implementation_graph.is_generic
    assert fallback.implementation_graph.selection_policy == "preferred"
    assert (
        fallback.backend_implementation_plans.plan_for("systemverilog").status
        is BackendPlanStatus.GENERIC_FALLBACK
    )
    assert (
        "incompatible"
        in fallback.backend_implementation_plans.plan_for("systemverilog").reason
    )
    ws = load_project_workspace(src, project=manifest)
    assert (
        load_profile_external_mappings(ws.manifest, ws.lock, "asic", fallback.ir) == ()
    )

    src.write_text(plain.replace("count + 1", "count + 2"))
    with pytest.raises(ExternalMappingError, match="missing or stale"):
        compile_file(src, top="Top", project=manifest, profile="asic")
    src.write_text(plain)
    (tmp_path / "rtl/counter.sv").write_text(HDL + "\n// changed")
    with pytest.raises(ValueError, match="dirty"):
        compile_file(src, top="Top", project=manifest, profile="asic")
    (tmp_path / "rtl/counter.sv").write_text(HDL)
    manifest.write_text(
        pinned.replace("[profiles.asic]", '[profiles.asic]\nmapping-mode="required"')
    )
    update_project_lock(manifest)
    with pytest.raises(ExternalMappingError, match="named interface"):
        compile_file(src, top="Top", project=manifest, profile="asic")


def test_invalid_mapping_mode_is_rejected(tmp_path):
    src, manifest = setup_project(tmp_path)
    manifest.write_text(
        manifest.read_text().replace(
            "[profiles.asic]", '[profiles.asic]\nmapping-mode="surprise"'
        )
    )
    update_project_lock(manifest)
    with pytest.raises(ValueError, match="mapping mode"):
        compile_file(src, top="Top", project=manifest, profile="asic")


def test_generic_mode_still_rejects_ambiguous_project_mappings(tmp_path):
    src, manifest = setup_project(tmp_path)
    text = manifest.read_text()
    text = text.replace("[profiles.asic]", '[profiles.asic]\nmapping-mode="generic"')
    text = text.replace(
        'external-mappings=["counter"]', 'external-mappings=["counter", "other"]'
    )
    other = (
        text[text.index("[external-mappings.counter]") :]
        .replace("[external-mappings.counter]", "[external-mappings.other]", 1)
        .replace(
            "[external-mappings.counter.ports]", "[external-mappings.other.ports]", 1
        )
    )
    manifest.write_text(text + "\n" + other)
    update_project_lock(manifest)
    with pytest.raises(ExternalMappingError, match="multiple physical mappings"):
        compile_file(src, top="Top", project=manifest, profile="asic")


def test_compare_uses_selected_physical_module_and_detects_mutation(tmp_path):
    from zlang.simulation_compare import SimulationComparisonError, compare_program

    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus unavailable")
    src, manifest = setup_project(tmp_path)
    events = [
        {"reset": {"rst": True}, "edges": ["clk"], "set": {"a": 0, "b": 0}},
        {"reset": {"rst": False}, "edges": ["clk"], "set": {"a": 1, "b": 0}},
        {"edges": ["clk"], "set": {"a": 0, "b": 1}},
    ]
    program = sim.compile(src, top="Top", project=manifest, profile="asic")
    assert program.physical_graph is not None
    result = compare_program(
        program,
        events,
        simulator="iverilog",
        artifact_directory=tmp_path / "correct",
        timeout=30,
    )
    assert result.native_trace == result.rtl_trace
    assert "PhysicalCounter" in (tmp_path / "correct/design.sv").read_text()
    macro = tmp_path / "rtl/counter.sv"
    assert "q<=q+1" in HDL
    macro.write_text(HDL.replace("q<=q+1", "q<=q+2"))
    update_project_lock(manifest)
    mutant = sim.compile(src, top="Top", project=manifest, profile="asic")
    with pytest.raises(SimulationComparisonError, match="simulation mismatch"):
        compare_program(
            mutant,
            events,
            simulator="iverilog",
            artifact_directory=tmp_path / "mutant",
            timeout=30,
        )
    assert not (tmp_path / "mutant/comparison.json").exists()


def test_formal_publication_rejects_mapped_physical_module(tmp_path):
    from zlang.ir.formal import FormalError
    from zlang.verification_publication import publish_compilation_verification_bundle

    src, manifest = setup_project(tmp_path)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    bundle = tmp_path / "bundle"
    with pytest.raises(FormalError, match="project-mapped physical modules"):
        publish_compilation_verification_bundle(result, bundle)
    assert not bundle.exists()


def test_preferred_reports_fallback_alongside_selected_mapping(tmp_path):
    from zlang.backend.external import ordinary_module_model_identity
    from zlang.backend.systemverilog import emit_target_artifact

    src, manifest = setup_project(tmp_path)
    mixed = SOURCE.replace(
        "module Top { clock clk reset rst @clk in a,b:bit out qa,qb:u8 x:Counter { en=a } y:Counter { en=b } qa=x.q qb=y.q }",
        "module Other { clock clk reset rst @clk in en:bit out q:u8 reg count:u8=0 count <- mux(en, truncate<8>(count + 1), count) q=count }\n"
        "module Top { clock clk reset rst @clk in a,b:bit out qa,qb:u8 x:Counter { en=a } y:Other { en=b } qa=x.q qb=y.q }",
    )
    assert mixed != SOURCE
    src.write_text(mixed)
    update_project_lock(manifest)
    original = compile_file(src, top="Top", project=manifest)
    by_name = {child.name: child for child in original.ir.children}
    counter_id = ordinary_module_model_identity(by_name["Counter"])
    other_id = ordinary_module_model_identity(by_name["Other"])
    base = manifest.read_text()
    base = (
        "\n".join(
            'model-identity="' + counter_id + '"'
            if line.startswith("model-identity=")
            else line
            for line in base.splitlines()
        )
        + "\n"
    )
    base = base.replace("[profiles.asic]", '[profiles.asic]\nmapping-mode="preferred"')
    base = base.replace(
        'external-mappings=["counter"]', 'external-mappings=["counter", "other"]'
    )
    base += """\n[external-mappings.other]
logical-module="Other"
backend="systemverilog"
physical-module="PhysicalCounter"
sources=["rtl/counter.sv"]
model-identity="MODEL"
[external-mappings.other.ports]
clk="clk"
rst="rst"
en="en"
q="q"
""".replace("MODEL", other_id)
    manifest.write_text(base)
    update_project_lock(manifest)
    result = compile_file(src, top="Top", project=manifest, profile="asic")
    assert result.implementation_graph.selection_policy == "preferred"
    assert len(result.implementation_graph.resources) == 1
    assert any(
        "Other" in item and "generic" in item
        for item in result.implementation_graph.legality_evidence
    )
    assert (
        "Other" in result.backend_implementation_plans.plan_for("systemverilog").reason
    )
    ws = load_project_workspace(src, project=manifest)
    mappings = load_profile_external_mappings(ws.manifest, ws.lock, "asic", result.ir)
    artifact = emit_target_artifact(
        result.ir, result.implementation_graph, external_mappings=mappings
    )
    assert dict(artifact.implementation.emitted_resource_counts) == {
        "PhysicalCounter": 1
    }
    with sim.load(
        src, top="Top", engine="native", project=manifest, profile="asic"
    ) as dut:
        dut.reset("rst", asserted=True)
        dut.edge("clk")
        dut.reset("rst", asserted=False)
        dut.set("a", 1)
        dut.set("b", 0)
        dut.edge("clk")
        dut.eval()
        assert (dut.get("qa"), dut.get("qb")) == (1, 0)

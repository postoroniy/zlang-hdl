"""Multi-clock hierarchy is mapped and erased entirely by the compiler."""

from __future__ import annotations

from pathlib import Path

import pytest

import zlang
from tests.simulation.differential import run_differential


SOURCE_CLOCK = "source_clock"
DESTINATION_CLOCK = "destination_clock"


def _source(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / f"{name}.zhl"
    path.write_text(text, encoding="utf-8")
    return path


def _cdc_level_hierarchy(tmp_path: Path, *, nested: bool) -> Path:
    middle = """
    module CdcMiddle {
      clock source_clock reset source_reset @source_clock
      clock destination_clock reset destination_reset @destination_clock
      in level:bit @source_clock
      out synced:bit @destination_clock
      inst leaf:CdcLeaf
      leaf.level=level
      synced=leaf.synced
    }
    """ if nested else ""
    child_type = "CdcMiddle" if nested else "CdcLeaf"
    return _source(
        tmp_path,
        "nested_cdc_level" if nested else "cdc_level_hierarchy",
        f"""
        module CdcLeaf {{
          clock source_clock reset source_reset @source_clock
          clock destination_clock reset destination_reset @destination_clock
          in level:bit @source_clock
          out synced:bit @destination_clock
          connect level -> synced {{ crossing sync_level }}
        }}
        {middle}
        module CdcTop {{
          clock source_clock reset source_reset @source_clock
          clock destination_clock reset destination_reset @destination_clock
          in level:bit @source_clock
          out synced:bit @destination_clock
          inst child:{child_type}
          child.level=level
          synced=child.synced
        }}
        """,
    )


def _async_fifo_hierarchy(tmp_path: Path) -> Path:
    return _source(
        tmp_path,
        "async_fifo_hierarchy",
        """
        module AsyncFifoChild {
          clock source_clock reset source_reset @source_clock
          clock destination_clock reset destination_reset @destination_clock
          in source:rv<u8> @source_clock
          out destination:rv<u8> @destination_clock
          connect source -> destination { crossing async_fifo(4) }
        }
        module AsyncFifoTop {
          clock source_clock reset source_reset @source_clock
          clock destination_clock reset destination_reset @destination_clock
          in source:rv<u8> @source_clock
          out destination:rv<u8> @destination_clock
          inst bridge:AsyncFifoChild
          connect source -> bridge.source
          connect bridge.destination -> destination
        }
        """,
    )


EVENTS = (
    {
        "set": {"level": 0},
        "reset": {"source_reset": True, "destination_reset": True},
        "edges": [SOURCE_CLOCK, DESTINATION_CLOCK],
    },
    {
        "set": {"level": 1},
        "reset": {"source_reset": False, "destination_reset": False},
        "edges": [SOURCE_CLOCK],
    },
    {"edges": [DESTINATION_CLOCK]},
    {"edges": [DESTINATION_CLOCK]},
    {"edges": [SOURCE_CLOCK, DESTINATION_CLOCK]},
)


@pytest.mark.parametrize("nested", (False, True))
def test_multiclock_child_matches_native_and_direct_sv(
    tmp_path: Path,
    nested: bool,
) -> None:
    source = _cdc_level_hierarchy(tmp_path, nested=nested)
    trace = run_differential(
        source,
        top="CdcTop",
        events=EVENTS,
        directory=tmp_path / ("nested_rtl" if nested else "direct_rtl"),
    )

    assert trace.native == trace.direct_sv
    assert trace.native[-1]["synced"] == 1


def test_multiclock_hierarchy_plan_has_only_root_domains_and_primitives(
    tmp_path: Path,
) -> None:
    source = _cdc_level_hierarchy(tmp_path, nested=True)
    first = zlang.sim.compile(source, top="CdcTop", engine="native").plan
    second = zlang.sim.compile(source, top="CdcTop", engine="native").plan

    assert first.to_bytes() == second.to_bytes()
    assert first.payload["canonical_ir_identity"].startswith("hierarchical:")
    assert [item["clock"] for item in first.payload["domains"]] == [
        SOURCE_CLOCK,
        DESTINATION_CLOCK,
    ]
    assert {item["clock"] for item in first.payload["edge_programs"]} == {
        SOURCE_CLOCK,
        DESTINATION_CLOCK,
    }
    assert not {
        "sync_level",
        "pulse_toggle",
        "handshake",
        "async_fifo",
        "module",
        "instance",
    } & {item["op"] for item in first.payload["nodes"]}


@pytest.mark.parametrize("active_low", (False, True))
def test_async_fifo_child_matches_native_and_direct_sv(
    tmp_path: Path, active_low: bool,
) -> None:
    source = _async_fifo_hierarchy(tmp_path)
    if active_low:
        text=source.read_text()
        for clock,reset in ((SOURCE_CLOCK,"source_reset"),(DESTINATION_CLOCK,"destination_reset")):
            text=text.replace(f"reset {reset} @{clock}",
                f"reset {reset} @{clock} {{mode asynchronous polarity active_low power_up unspecified}}")
        source.write_text(text)

    events = (
        {
            "set": {
                "source": {"payload": 0, "valid": 0},
                "destination": {"ready": 0},
            },
            "reset": {"source_reset": True, "destination_reset": True},
            "edges": [SOURCE_CLOCK, DESTINATION_CLOCK],
        },
        {
            "set": {"source": {"payload": 0x31, "valid": 1}},
            "reset": {"source_reset": False, "destination_reset": False},
            "edges": [SOURCE_CLOCK],
        },
        {
            "set": {"source": {"payload": 0x52, "valid": 1}},
            "edges": [SOURCE_CLOCK],
        },
        {"set": {"source": {"payload": 0, "valid": 0}}, "edges": [SOURCE_CLOCK]},
        {"edges": [DESTINATION_CLOCK]},
        {"edges": [DESTINATION_CLOCK]},
        {"set": {"destination": {"ready": 1}}, "edges": [DESTINATION_CLOCK]},
        {"edges": [SOURCE_CLOCK, DESTINATION_CLOCK]},
        {"edges": [SOURCE_CLOCK, DESTINATION_CLOCK]},
    )
    trace = run_differential(
        source,
        top="AsyncFifoTop",
        events=events,
        directory=tmp_path / "async_fifo_rtl",
    )

    assert trace.native == trace.direct_sv
    transferred = [
        item["destination_payload"]
        for item in trace.native
        if item["destination_valid"]
    ]
    assert transferred == [0x31, 0x52]
    import subprocess
    from zlang.backend.systemverilog import emit
    from zlang.compiler import compile_source
    rtl=tmp_path/'fifo.sv'
    rtl.write_text(emit(compile_source(source.read_text(),top='AsyncFifoTop').ir))
    level0,level1=(0,1) if active_low else (1,0)
    bench=tmp_path/'tb.sv'
    bench.write_text(f"""module tb;
 reg source_clock=0,destination_clock=0,source_reset={level0},destination_reset={level0};
 reg[7:0]source_payload=0;reg source_valid=0,destination_ready=0;
 wire source_ready,destination_valid;wire[7:0]destination_payload;integer received=0;
 AsyncFifoTop dut(.*);
 task wr;begin #1;source_clock=1;#1;source_clock=0;#1;end endtask
 task rd;begin #1;destination_clock=1;#1;destination_clock=0;#1;end endtask
 initial begin wr();rd();source_reset={level1};destination_reset={level1};
 source_valid=1;source_payload=8'h31;wr();source_payload=8'h52;wr();source_valid=0;wr();
 repeat(5)rd();destination_ready=1;
 repeat(10)begin
 if(destination_valid)begin
 if(destination_payload!==(received==0?8'h31:8'h52)||received>=2)$fatal(1,"FIFO queue");received=received+1;
 end rd();end
 if(received!=2)$fatal(1,"FIFO missing beat");$finish;end endmodule""")
    subprocess.run(['iverilog','-g2012','-s','tb','-o',str(tmp_path/'fifo.vvp'),str(rtl),str(bench)],check=True,capture_output=True,timeout=30)
    subprocess.run(['vvp',str(tmp_path/'fifo.vvp')],check=True,capture_output=True,timeout=30)
def _nested_reset_source(depth, active_low):
    polarity = "active_low" if active_low else "active_high"
    domains = f"""clock left_clk async reset left_rst @left_clk {{polarity {polarity} release synchronized}}
 clock right_clk async reset right_rst @right_clk {{polarity {polarity} release synchronized}}"""
    ports = "in x:u4 @left_clk in z:u4 @right_clk out left:u4 @left_clk out right:u4 @right_clk"
    source = f"""module Leaf {{{domains} {ports}
 reg l:u4 @left_clk=0 reg r:u4 @right_clk=0
 rule L @left_clk when 1 {{l<-x}}
 rule R @right_clk when 1 {{r<-z}}
 left=l right=r }}"""
    child = "Leaf"
    for n in range(depth):
        name = "Top" if n == depth - 1 else f"Middle{n}"
        source += f"module {name} {{{domains} {ports} c:{child}{{x z}} left=c.left right=c.right}}"
        child = name
    return source


def _reset_events_and_reference():
    events = [
        {"set": {"x": 9, "z": 6}, "reset": {"left_rst": True, "right_rst": True}},
        {"reset": {"left_rst": False, "right_rst": False}},
        {"edges": ["left_clk"]},
        {"edges": ["left_clk"]},
        {"edges": ["left_clk"]},
        {"edges": ["right_clk"]},
        {"edges": ["right_clk"]},
        {"edges": ["right_clk"]},
        {"set": {"x": 3, "z": 12}, "reset": {"left_rst": True}},
        {"edges": ["right_clk"]},
        {"reset": {"left_rst": False}},
        {"edges": ["left_clk"]},
        {"edges": ["left_clk"]},
        {"edges": ["left_clk"]},
        {"reset": {"right_rst": True}},
        {"set": {"x": 5, "z": 10}, "edges": ["left_clk"]},
        {"reset": {"right_rst": False}},
        {"edges": ["left_clk", "right_clk"]},
        {"edges": ["right_clk"]},
        {"edges": ["left_clk", "right_clk"]},
    ]
    asserted = {"left_rst": False, "right_rst": False}
    released = {"left_clk": 0, "right_clk": 0}
    inputs = {"x": 0, "z": 0}
    state = {"left": 0, "right": 0}
    expected = []
    for event in events:
        inputs.update(event.get("set", {}))
        asserted.update(event.get("reset", {}))
        for clock, reset, port, input_ in (
            ("left_clk", "left_rst", "left", "x"),
            ("right_clk", "right_rst", "right", "z"),
        ):
            if asserted[reset]:
                state[port] = 0
                released[clock] = 0
            elif clock in event.get("edges", ()):
                if released[clock] < 2:
                    state[port] = 0
                    released[clock] += 1
                else:
                    state[port] = inputs[input_]
        expected.append(dict(state))
    return events, expected


def _reset_contract(active_low):
    def asserted(name):
        return f"!{name}" if active_low else name
    edge = "negedge" if active_low else "posedge"
    return f"""module contract(input clk,left_rst,right_rst,input[3:0]x,z);
 wire[3:0]left,right;Top dut(.left_clk(clk),.right_clk(clk),.*);
 reg[1:0]ls,rs;reg[3:0]l,r;reg started=0;
 always @(posedge clk) begin
 if(!started)assume({asserted("left_rst")} && {asserted("right_rst")});
 started<=1;if(started)begin assert(left==l);assert(right==r);end end
 always @(posedge clk or {edge} left_rst)
 if({asserted("left_rst")})begin ls<=0;l<=0;end
 else begin ls<={{ls[0],1'b1}};if(!ls[1])l<=0;else l<=x;end
 always @(posedge clk or {edge} right_rst)
 if({asserted("right_rst")})begin rs<=0;r<=0;end
 else begin rs<={{rs[0],1'b1}};if(!rs[1])r<=0;else r<=z;end
 endmodule"""


@pytest.mark.parametrize("depth", (2, 3))
@pytest.mark.parametrize("active_low", (False, True))
def test_nested_multiclock_synchronized_release_has_one_root_owner(
    tmp_path, depth, active_low
):
    import re
    import subprocess
    from zlang.backend.systemverilog import emit
    from zlang.compiler import compile_source
    from zlang.formal import run_verilog_formal
    from zlang.ir.formal import FormalStatus, ProofMode
    from zlang.semantic import SemanticError

    source = _nested_reset_source(depth, active_low)
    path = _source(tmp_path, "nested_reset", source)
    events, expected = _reset_events_and_reference()
    trace = run_differential(
        path, top="Top", events=events, directory=tmp_path, timeout=30
    )
    assert trace.native == tuple(expected)
    assert trace.direct_sv == tuple(expected)
    rtl = emit(compile_source(source, top="Top").ir)
    # Exactly one release conditioner per root domain; no stage at any child.
    assert len(re.findall(r"logic \[1:0\] zlang_reset_release_", rtl)) == 2
    (tmp_path / "dut.sv").write_text(rtl)
    steps = []
    for event, want in zip(events, expected, strict=True):
        steps.append("left_clk=0;right_clk=0;")
        steps.extend(f"{name}={value};" for name, value in event.get("set", {}).items())
        steps.extend(
            f"{name}={int(not value if active_low else value)};"
            for name, value in event.get("reset", {}).items()
        )
        steps.append("#1;")
        steps.extend(f"{clock}=1;" for clock in event.get("edges", ()))
        steps.append("#1;left_clk=0;right_clk=0;#1;")
        steps.append(
            f"if(left!==4'd{want['left']}||right!==4'd{want['right']})$fatal(1,\"reset release\");"
        )
    initial = 1 if active_low else 0
    tb = (
        f"""module tb;reg left_clk=0,right_clk=0,left_rst={initial},right_rst={initial};
 reg[3:0]x=0,z=0;wire[3:0]left,right;Top dut(.*);initial begin """
        + "".join(steps)
        + "$finish;end endmodule"
    )
    (tmp_path / "tb.sv").write_text(tb)
    subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-s",
            "tb",
            "-o",
            str(tmp_path / "sim"),
            str(tmp_path / "dut.sv"),
            str(tmp_path / "tb.sv"),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    subprocess.run(
        ["vvp", str(tmp_path / "sim")], check=True, capture_output=True, timeout=30
    )

    def prove(text, directory):
        return run_verilog_formal(
            text + _reset_contract(active_low),
            top="contract",
            property_id="nested.reset.release",
            mode=ProofMode.PROVE,
            depth=8,
            timeout_seconds=30,
            solver="z3",
            systemverilog=True,
            flatten=True,
            work_directory=directory,
        )

    # Formal proves both reset contracts with coincident clocks; independent
    # and paused clocks are exercised above in native and both RTL simulators.
    result = prove(rtl, tmp_path / "proof")
    assert result.status is FormalStatus.PROVEN, result.reason
    bad = source.replace("release synchronized", "release externally_synchronized", 1)
    with pytest.raises(SemanticError, match="clock/reset contract"):
        compile_source(bad, top="Top")
    if depth == 2 and not active_low:
        broken, count = re.subn(
            r"\.left_rst\(zlang_reset_effective_[A-Za-z0-9_]+\)",
            ".left_rst(left_rst)",
            rtl,
        )
        assert count > 0
        result = prove(broken, tmp_path / "early-release")
        assert result.status is FormalStatus.FAILED, result.reason

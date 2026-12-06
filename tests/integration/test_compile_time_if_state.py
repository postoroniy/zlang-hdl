"""A missing static else means no false-branch update, never an AST item."""

import subprocess

import pytest

from tests.simulation.differential import run_differential
from zlang.ast.nodes import CompileTimeIfDecl, NameExpr, NextAssignment
from zlang.backend.systemverilog import emit
from zlang.compiler import compile_source
from zlang.formal import run_verilog_formal
from zlang.ir.expressions import InputRef
from zlang.ir.formal import FormalStatus, ProofMode
from zlang.parser import parse


@pytest.mark.parametrize("enabled", (0, 1))
def test_static_if_without_else_preserves_update_hold_and_reset(tmp_path, enabled):
    source = f"""module Static<Enabled={enabled}> {{
 clock clk reset rst
 in x:bits<8> out y:bits<8>
 reg q:bits<8>=7
 if Enabled {{q <- x}}
 y=q
}}"""
    syntax = parse(source)
    branch = next(
        item for item in syntax.ordered_items if isinstance(item, CompileTimeIfDecl)
    )
    assert branch.when_false == ()
    assert len(branch.when_true) == 1
    action = branch.when_true[0]
    assert isinstance(action, NextAssignment)
    assert action.target == "q"
    assert isinstance(action.expression, NameExpr) and action.expression.name == "x"
    assert branch.origin.start_line == 5
    result = compile_source(source)
    assert result.ir.registers[0].initial.value == 7
    assert len(result.ir.next_assignments) == enabled
    if enabled:
        update = result.ir.next_assignments[0]
        assert update.target.name == "q"
        assert isinstance(update.expression, InputRef) and update.expression.name == "x"
    path = tmp_path / "static.zhl"
    path.write_text(source)
    events = [
        {"set": {"x": 0}, "reset": {"rst": True}, "edges": ["clk"]},
        {"set": {"x": 17}, "reset": {"rst": False}},
        {"edges": ["clk"]},
        {"set": {"x": 249}},
        {"edges": ["clk"]},
        {"set": {"x": 3}, "reset": {"rst": True}},
        {"edges": ["clk"]},
        {"set": {"x": 85}, "reset": {"rst": False}},
        {"edges": ["clk"]},
    ]
    # A separate old-state model owns the expected synchronous transitions.
    state = 7
    reset = False
    value = 0
    expected = []
    for event in events:
        value = event.get("set", {}).get("x", value)
        reset = event.get("reset", {}).get("rst", reset)
        if "clk" in event.get("edges", ()):
            state = 7 if reset else value if enabled else state
        expected.append({"y": state})
    trace = run_differential(
        path, top="Static", events=events, directory=tmp_path, timeout=30
    )
    assert trace.native == tuple(expected)
    assert trace.direct_sv == tuple(expected)
    rtl = emit(result.ir)
    (tmp_path / "dut.sv").write_text(rtl)
    checks = []
    for event, want in zip(events, expected, strict=True):
        checks.append("clk=0;")
        if "x" in event.get("set", {}):
            checks.append(f"x=8'd{event['set']['x']};")
        if "rst" in event.get("reset", {}):
            checks.append(f"rst={int(event['reset']['rst'])};")
        checks.append("#1;")
        if "clk" in event.get("edges", ()):
            checks.append("clk=1;#1;clk=0;#1;")
        checks.append(f'if(y!==8\'d{want["y"]})$fatal(1,"static branch state");')
    bench = (
        """module tb;reg clk=0,rst=0;reg[7:0]x=0;wire[7:0]y;
 Static dut(.*);initial begin """
        + "".join(checks)
        + "$finish;end endmodule"
    )
    (tmp_path / "tb.sv").write_text(bench)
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
    contract = f"""module contract(input clk,rst,input[7:0]x);
 wire[7:0]y;Static dut(.*);reg[7:0]reference;reg started=0;
 always @(posedge clk) begin
 if(!started)assume(rst);started<=1;
 if(started)assert(y==reference);
 if(rst)reference<=8'd7;else if({enabled})reference<=x;
 end endmodule"""
    proof = run_verilog_formal(
        rtl + contract,
        top="contract",
        property_id="static.if.state",
        mode=ProofMode.PROVE,
        depth=8,
        timeout_seconds=30,
        solver="z3",
        systemverilog=True,
        flatten=True,
        work_directory=tmp_path / "proof",
    )
    assert proof.status is FormalStatus.PROVEN, proof.reason

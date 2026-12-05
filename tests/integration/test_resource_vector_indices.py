"""Typed resource values index vectors without parent-local range facts."""

import re
import subprocess

import pytest

from tests.simulation.differential import run_differential
from zlang import sim
from zlang.backend.systemverilog import emit_artifact
from zlang.compiler import compile_source
from zlang.formal import run_verilog_formal
from zlang.ir.formal import FormalStatus, ProofMode
from zlang.semantic import SemanticError


def resource_source(kind):
    return f"""module Top {{
 clock clk reset rst
 in values:vec<4,u8> in address:u2 in data:{kind}
 in push,pop,read_enable,write_enable:bit in incoming:rv<{kind}>
 out fifo_y,ram_y,rom_y,rv_y:u8
 out fifo_index,ram_index,rom_index:{kind} out fifo_valid:bit
 fifo q:fifo<{kind},2>
 q.data=data q.push=push & q.ready q.pop=pop & q.valid
 memory m:mem<{kind},4>@clk {{read_write_port a init 0 read_latency 1
 collision old reset{{contents preserve read_data clear}}}}
 m.a.read_enable=read_enable m.a.write_enable=write_enable
 m.a.address=address m.a.write_data=data
 rom r:rom<{kind},4>{{read_latency 1 init [3,2,1,0]}}
 r.read_address=address
 incoming.ready=1
 fifo_y=(q.valid ? values[q.front] : 0)
 ram_y=values[m.a.read_data] rom_y=values[r.read_data]
 rv_y=values[incoming.payload]
 fifo_index=q.front fifo_valid=q.valid
 ram_index=m.a.read_data rom_index=r.read_data
}}"""


def index_contract():
    # The proof checks indexing of each observed resource value, without
    # assuming DUT/reference storage state correspondence or adding cutpoints.
    return """module contract(input clk,rst,input[3:0][7:0]values,
 input[1:0]address,data,incoming_payload,
 input push,pop,read_enable,write_enable,incoming_valid);
 wire[7:0]fifo_y,ram_y,rom_y,rv_y;
 wire[1:0]fifo_index,ram_index,rom_index;
 wire fifo_valid,incoming_ready;
 Top dut(.*);
 always @* begin
 assert(fifo_y==(fifo_valid ? values[fifo_index] : 8'd0));
 assert(ram_y==values[ram_index]);assert(rom_y==values[rom_index]);
 assert(rv_y==values[incoming_payload]);assert(incoming_ready);
 end endmodule"""


def prove(rtl, directory, companions):
    return run_verilog_formal(
        rtl + index_contract(),
        top="contract",
        property_id="resource.indices",
        mode=ProofMode.PROVE,
        depth=8,
        timeout_seconds=30,
        solver="z3",
        systemverilog=True,
        flatten=True,
        work_directory=directory,
        auxiliary_files=companions,
    )


def index_events():
    events = []
    # Empty/full, stalled outputs, simultaneous push/pop, old-data collisions,
    # held reads, and a second reset epoch with preserved memory contents.
    controls = [
        (0, 0, 0, 0, 0, 0, 1),
        (0, 3, 1, 0, 1, 1, 0),
        (1, 2, 1, 0, 1, 1, 0),
        (2, 1, 1, 0, 1, 1, 0),
        (3, 0, 0, 1, 1, 1, 0),
        (0, 1, 1, 1, 1, 0, 0),
        (1, 0, 0, 1, 0, 0, 0),
        (2, 3, 0, 1, 1, 0, 0),
        (3, 2, 0, 0, 1, 0, 1),
        (0, 0, 0, 0, 1, 0, 0),
        (1, 1, 0, 0, 1, 0, 0),
        (2, 2, 0, 0, 1, 0, 0),
        (3, 3, 0, 0, 1, 0, 0),
    ]
    queue = []
    memory = [0] * 4
    ram = rom = 0
    expected = []
    for n, (address, data, push, pop, read, write, reset) in enumerate(controls):
        values = [17 + n, 53 + n, 101 + n, 193 + n]
        payload = n % 4
        if reset:
            queue = []
            ram = rom = 0
        else:
            if read:
                ram = memory[address]
            if write:
                memory[address] = data
            rom = 3 - address
            can_push = push and len(queue) < 2
            can_pop = pop and bool(queue)
            if can_pop:
                queue.pop(0)
            if can_push:
                queue.append(data)
        row = {
            "fifo_y": values[queue[0]] if queue else 0,
            "ram_y": values[ram],
            "rom_y": values[rom],
            "rv_y": values[payload],
            "fifo_valid": int(bool(queue)),
            "ram_index": ram,
            "rom_index": rom,
            "incoming_ready": 1,
        }
        if queue:
            row["fifo_index"] = queue[0]
        expected.append(row)
        events.append(
            {
                "set": {
                    "values": values,
                    "address": address,
                    "data": data,
                    "push": push,
                    "pop": pop,
                    "read_enable": read,
                    "write_enable": write,
                    "incoming": {"payload": payload, "valid": n % 2},
                },
                "reset": {"rst": bool(reset)},
                "edges": ["clk"],
            }
        )
    return events, expected


def icarus(rtl, events, expected, directory):
    checks = []
    for event, want in zip(events, expected, strict=True):
        inputs = event["set"]
        checks.append("clk=0;rst=" + str(int(event["reset"]["rst"])) + ";")
        checks.append(
            "values={"
            + ",".join("8'd" + str(v) for v in reversed(inputs["values"]))
            + "};"
        )
        for key in ("address", "data", "push", "pop", "read_enable", "write_enable"):
            checks.append(f"{key}={inputs[key]};")
        checks.append(
            f"incoming_payload={inputs['incoming']['payload']};incoming_valid={inputs['incoming']['valid']};#1;clk=1;#1;clk=0;#1;"
        )
        for key, value in want.items():
            checks.append(f'if({key}!=={value})$fatal(1,"{key}");')
    for tag in ("x", "z"):
        checks.append(
            "clk=0;rst=1;#1;clk=1;#1;clk=0;rst=0;"
            "values={8'hff,8'h00,8'hff,8'h00};address=0;"
            f"data='{tag};incoming_payload='{tag};"
            + "push=1;pop=0;read_enable=1;write_enable=1;"
            "repeat(2)begin #1;clk=1;#1;clk=0;end #1;"
            "if(fifo_y!==8'bxxxxxxxx||ram_y!==8'bxxxxxxxx||rv_y!==8'bxxxxxxxx)"
            '$fatal(1,"tagged resource index");'
            'if(rom_y!==8\'hff)$fatal(1,"isolated ROM output");'
        )
    tb = (
        """module tb;reg clk=0,rst=0;reg[3:0][7:0]values;
 reg[1:0]address,data,incoming_payload;
 reg push,pop,read_enable,write_enable,incoming_valid;
 wire[7:0]fifo_y,ram_y,rom_y,rv_y;
 wire[1:0]fifo_index,ram_index,rom_index;wire fifo_valid,incoming_ready;
 Top dut(.*);initial begin """
        + "".join(checks)
        + "$finish;end endmodule"
    )
    (directory / "dut.sv").write_text(rtl)
    (directory / "tb.sv").write_text(tb)
    subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-s",
            "tb",
            "-o",
            str(directory / "sim"),
            str(directory / "dut.sv"),
            str(directory / "tb.sv"),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    subprocess.run(
        ["vvp", str(directory / "sim")],
        check=True,
        capture_output=True,
        timeout=30,
        cwd=directory,
    )


@pytest.mark.parametrize("kind", ("u2", "bits<2>"))
def test_resource_indices_match_independent_storage_and_layout_reference(
    tmp_path, kind
):
    source = resource_source(kind)
    path = tmp_path / "indices.zhl"
    path.write_text(source)
    events, expected = index_events()
    trace = run_differential(
        path, top="Top", events=events, directory=tmp_path, timeout=30
    )
    for backend in (trace.native, trace.direct_sv):
        for actual, want in zip(backend, expected, strict=True):
            assert {key: actual[key] for key in want} == want
    artifact = emit_artifact(compile_source(source).ir)
    rtl = artifact.text
    companions = {item.logical_path: item.text for item in artifact.companions}
    for name, text in companions.items():
        (tmp_path / name).write_text(text)
    icarus(rtl, events, expected, tmp_path)
    proof = prove(rtl, tmp_path / "proof", companions)
    assert proof.status is FormalStatus.PROVEN, proof.reason
    # Refreshing storage with U or X produces X under the public contract.
    # ROM and binary protocol observations remain independent known controls.
    program = sim.compile(path, logic_state=True)
    for tag in ("u", "x"):
        with program.create() as dut:
            dut.set("values", [0, 255, 0, 255])
            dut.set("address", 0)
            dut.set("read_enable", 1)
            dut.set("write_enable", 1)
            dut.set("push", 1)
            dut.set("pop", 0)
            dut.set("incoming", {"payload": 0, "valid": 1})
            dut.reset("rst", asserted=True)
            dut.edge("clk")
            dut.reset("rst", asserted=False)
            dut.set_logic("data", tag * 2)

            dut.edge("clk")
            dut.edge("clk")
            actual = dut.eval()
            for key in ("fifo_y", "ram_y"):
                assert actual[key].to_bits() == "xxxxxxxx"
            assert actual["rom_y"].to_bits() == "11111111"
            assert actual["rv_y"].to_bits() == "00000000"
    # The public tagged setter accepts scalar wires. Carry those tags through
    # an explicitly bound protocol field instead of inventing a protocol API.
    tagged_source = f"""module Receiver {{clock clk reset rst
 in values:vec<4,u8> in incoming:rv<{kind}> out y:u8
 incoming.ready=1 y=values[incoming.payload]}}
 module Tagged {{clock clk reset rst in values:vec<4,u8> in index:{kind} out y:u8
 c:Receiver{{values}} c.incoming.payload=index c.incoming.valid=1 y=c.y}}"""
    tagged_path = tmp_path / "tagged.zhl"
    tagged_path.write_text(tagged_source)
    with sim.compile(tagged_path, top="Tagged", logic_state=True).create() as dut:
        dut.set("values", [0, 255, 0, 255])
        for tag in ("u", "x"):
            dut.set_logic("index", tag * 2)
            assert dut.eval()["y"].to_bits() == tag * 8
            dut.set("values", [255] * 4)
            assert dut.eval()["y"].to_bits() == "11111111"
            dut.set("values", [0, 255, 0, 255])
    # Keep address widths and ROM literals valid: these must reject because of
    # the resource index, not a different invalid storage declaration.
    with pytest.raises(SemanticError, match="range|within"):
        compile_source(resource_source("u3"))
    with pytest.raises(SemanticError, match="unsigned"):
        compile_source(resource_source("s3"))
    if kind == "u2":
        mutated, count = re.subn(r"(assign fifo_y = )(.*);", r"\1((\2) ^ 8'd1);", rtl)
        assert count == 1
        bad = prove(mutated, tmp_path / "mutated", companions)
        assert bad.status is FormalStatus.FAILED, bad.reason

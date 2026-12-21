"""Proofs of public stdlib specializations against independent models."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

import pytest

from tests.support.stdlib_formal import run
from tools.stdlib_formal_coverage import component_compiler_sha256, component_recipe_sha256
from zlang.backend.systemverilog import emit_artifact
from zlang.compiler import compile_source
from zlang.ir.formal import FormalStatus, ProofMode


ROOT = Path(__file__).resolve().parents[2]
FORMAL_TOOLS = all(shutil.which(tool) for tool in ("yosys", "sby", "yosys-abc", "z3"))

PWM = """
import std.peripheral.pwm
module PwmDut {
    clock clk reset rst
    in enable, reset_active : bit
    out pin : bit
    out phase : u16
    core : Pwm16<PERIOD=4,DUTY=2> { enable reset_active }
    pin = core.pin
    phase = core.phase
}
"""
PWM_CONTRACT = """
module contract(input wire logic clk, rst, enable, reset_active);
    wire pin;
    wire [15:0] phase;
    PwmDut dut(.clk(clk), .rst(rst), .enable(enable), .reset_active(reset_active),
               .pin(pin), .phase(phase));
    reg [1:0] reference_phase;
    reg started = 0;
    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst || !enable) reference_phase <= 0;
        else reference_phase <= reference_phase + 2'd1;
        if (started) begin
            assert(phase == {14'd0, reference_phase});
            assert(pin == (enable && !reset_active && !reference_phase[1]));
        end
    end
endmodule
"""

FIFO = """
import std.stream.core
module FifoDut {
    clock clk reset rst
    in input : rv<u3>
    out output : rv<u3>
    queue : RvFifo<T=u3,D=2>
    input -> queue.input
    queue.output -> output
}
"""
FIFO_CONTRACT = """
module contract(input wire logic clk, rst, input_valid, output_ready,
                input wire logic [2:0] input_payload);
    wire input_ready, output_valid;
    wire [2:0] output_payload;
    FifoDut dut(.clk(clk), .rst(rst), .input_valid(input_valid),
                .input_payload(input_payload), .input_ready(input_ready),
                .output_valid(output_valid), .output_payload(output_payload),
                .output_ready(output_ready));
    // Shift queue. The reference has no ring pointers or DUT-derived enables.
    reg [2:0] first, second;
    reg [1:0] count;
    wire valid_expected = !rst && count != 0;
    wire pop = valid_expected && output_ready;
    wire ready_expected = !rst && (count < 2 || pop);
    wire push = ready_expected && input_valid;
    reg started = 0;
    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst) count <= 0;
        else begin
            case ({push, pop})
                2'b10: begin
                    if (count == 0) first <= input_payload;
                    else second <= input_payload;
                    count <= count + 2'd1;
                end
                2'b01: begin
                    first <= second;
                    count <= count - 2'd1;
                end
                2'b11: begin
                    if (count == 1) first <= input_payload;
                    else begin first <= second; second <= input_payload; end
                end
                default: begin end
            endcase
        end
        if (started) begin
            assert(input_ready == ready_expected);
            assert(output_valid == valid_expected);
            if (valid_expected) assert(output_payload == first);
        end
    end
endmodule
"""

FIR = """
import std.dsp.fir
module FirDut {
    clock clk reset rst
    in input : rv<fixed<3,1>>
    out output : rv<fixed<7,2>>
    taps : vec<2,fixed<3,1>> = [0.5, -1.5]
    core : RvFirFixedExact<SW=3,SF=1,CW=3,CF=1,N=2,coefficients=taps>
    input -> core.input
    core.output -> output
}
"""
FIR_CONTRACT = """
module contract(input wire logic clk, rst, input_valid, output_ready,
                input wire logic signed [2:0] input_payload);
    wire input_ready, output_valid;
    wire signed [6:0] output_payload;
    FirDut dut(.clk(clk), .rst(rst), .input_valid(input_valid),
               .input_payload(input_payload), .input_ready(input_ready),
               .output_valid(output_valid), .output_payload(output_payload),
               .output_ready(output_ready));
    reg started = 0;
    reg pending;
    reg signed [2:0] previous_sample;
    reg signed [6:0] expected;
    // The synchronous reset clears pending on the edge. The FIR's
    // combinational handshake remains visible during assertion of reset.
    wire valid_expected = pending;
    wire ready_expected = !pending || output_ready;
    wire signed [6:0] current_raw = {{4{input_payload[2]}}, input_payload};
    wire signed [6:0] history_raw = {{4{previous_sample[2]}}, previous_sample};
    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst) begin
            pending <= 0;
            previous_sample <= 0;
        end else if (ready_expected) begin
            pending <= input_valid;
            if (input_valid) begin
                // Coefficients have stored integers 1 and -3. The independent
                // reference uses exact integer arithmetic on the stored words.
                expected <= current_raw - history_raw - (history_raw <<< 1);
                previous_sample <= input_payload;
            end
        end
        if (started) begin
            assert(input_ready == ready_expected);
            assert(output_valid == valid_expected);
            if (valid_expected) assert(output_payload == expected);
        end
    end
endmodule
"""

SECDED = """
import std.coding.secded
module SecdedDut {
    in payload : bits<4>
    in i,j : u3
    code = secded_encode<K=4>(payload)
    out encoded : bits<8> = code
    one : u8 = 1
    mi : bits<8> = bitcast<bits<8>>(one) << i
    mj : bits<8> = bitcast<bits<8>>(one) << j
    clean = secded_decode<K=4>(code)
    corrected = secded_decode<K=4>(code ^ mi)
    double_error = secded_decode<K=4>(code ^ mi ^ mj)
    out clean_roundtrip : bit = clean.data_valid & (clean.data == payload) & (clean.status == SecdedStatus.clean)
    out every_single_bit : bit = corrected.data_valid & (corrected.data == payload) & (corrected.status == SecdedStatus.corrected)
    out every_distinct_bit_pair : bit =
        (i == j) | (~double_error.data_valid & (double_error.status == SecdedStatus.detected_uncorrectable))
}
"""
SECDED_CONTRACT = """
module contract(input wire logic [3:0] payload, input wire logic [2:0] i,j);
    wire [7:0] encoded;
    wire clean_roundtrip, every_single_bit, every_distinct_bit_pair;
    SecdedDut dut(.payload(payload), .i(i), .j(j), .encoded(encoded),
                  .clean_roundtrip(clean_roundtrip), .every_single_bit(every_single_bit),
                  .every_distinct_bit_pair(every_distinct_bit_pair));
    wire p1 = payload[0] ^ payload[1] ^ payload[3];
    wire p2 = payload[0] ^ payload[2] ^ payload[3];
    wire p4 = payload[1] ^ payload[2] ^ payload[3];
    wire [6:0] hamming = {payload[3:1],p4,payload[0],p2,p1};
    always @* begin
        assert(encoded == {^hamming,hamming});
        assert(clean_roundtrip);
        assert(every_single_bit);
        assert(every_distinct_bit_pair);
    end
endmodule
"""


CRC32 = """
import std.coding.crc
module CrcDut {
    clock clk reset rst
    in incoming : rv<CrcByteBeat>
    out outgoing : rv<bits<32>>
    crc : RvCrc32Byte
    incoming -> crc.input
    crc.output -> outgoing
}
"""
CRC32_CONTRACT = """
module contract(input wire logic clk, rst, incoming_valid, incoming_payload_last, outgoing_ready,
                input wire logic [7:0] incoming_payload_data);
    wire incoming_ready, outgoing_valid;
    wire [31:0] outgoing_payload;
    CrcDut dut(.*);
    // Use the normal polynomial with a left shift and reverse the result only
    // at the boundary. The serial reference consumes each byte LSB first.
    function automatic [31:0] polynomial_byte(input [31:0] state, input [7:0] data);
        reg [31:0] remainder;
        begin
            remainder = state;
            for (integer i = 0; i < 8; i = i + 1) begin
                if (remainder[31] ^ data[i]) remainder = (remainder << 1) ^ 32'h04c11db7;
                else remainder = remainder << 1;
            end
            polynomial_byte = remainder;
        end
    endfunction
    function automatic [31:0] reflect(input [31:0] word);
        for (integer i = 0; i < 32; i = i + 1) reflect[i] = word[31-i];
    endfunction

    reg started = 0, pending;
    reg [31:0] state, checksum;
    wire ready_expected = !pending || outgoing_ready;
    wire [31:0] next_word = polynomial_byte(state, incoming_payload_data);
    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst) begin
            state <= '1;
            pending <= 0;
            checksum <= 0;
        end else begin
            if (pending && outgoing_ready) pending <= 0;
            if (incoming_valid && ready_expected) begin
                if (incoming_payload_last) begin
                    pending <= 1;
                    state <= '1;
                    checksum <= ~reflect(next_word);
                end else state <= next_word;
            end
        end
        if (started) begin
            assert(incoming_ready == ready_expected);
            assert(outgoing_valid == pending);
            if (pending) assert(outgoing_payload == checksum);
        end
    end
endmodule
"""


SRAM = """
import std.soc.memory
module SramDut {
    clock clk reset rst
    in reset_active : bit
    interface regbus : RegBus<32,32>.responder
    core : SocSram32<WORDS=2> {reset_active}
    regbus -> core.regbus
}
"""
SRAM_CONTRACT = """
module contract(
    input wire logic clk,rst,reset_active,
    input wire logic [31:0] address,write_data,
    input wire logic write,request_valid,response_ready,
    input wire logic [3:0] strobe
);
    wire request_ready,response_valid,response_error;
    wire [31:0] response_data;
    SramDut dut(
        .clk(clk), .rst(rst), .reset_active(reset_active),
        .regbus_request_payload_addr(address), .regbus_request_payload_write(write),
        .regbus_request_payload_wdata(write_data), .regbus_request_payload_wstrb(strobe),
        .regbus_request_valid(request_valid), .regbus_request_ready(request_ready),
        .regbus_response_valid(response_valid), .regbus_response_ready(response_ready),
        .regbus_response_payload_rdata(response_data), .regbus_response_payload_error(response_error)
    );

    // One arbitrary byte lane gives a universal per-byte result without
    // placing an equality assumption on any DUT state or memory cell.
    (* anyconst *) reg [1:0] lane;
    reg [7:0] word0=0, word1=0;
    reg [7:0] saved_byte;
    reg pending, saved_error, saved_write;
    reg started=0;
    wire ready_expected = !reset_active && !pending;
    wire valid_expected = !reset_active && pending;
    wire legal = address == 0 || address == 4;

    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst) begin
            pending <= 0;
            saved_byte <= 0;
            saved_error <= 0;
            saved_write <= 0;
        end else if (request_valid && ready_expected) begin
            pending <= 1;
            saved_error <= !legal;
            saved_write <= write;
            saved_byte <= address == 0 ? word0 : word1;
            if (legal && write && strobe[lane]) begin
                if (address == 0) word0 <= write_data[lane*8 +: 8];
                else word1 <= write_data[lane*8 +: 8];
            end
        end else if (valid_expected && response_ready) pending <= 0;

        if (started) begin
            assert(request_ready == ready_expected);
            assert(response_valid == valid_expected);
            if (valid_expected) begin
                assert(response_error == saved_error);
                if (saved_error || saved_write) assert(response_data == 0);
                else assert(response_data[lane*8 +: 8] == saved_byte);
            end
        end
    end
endmodule
"""

SRAM_MUTATIONS = {
    "ignore-strobes": (
        "assign zlang_table_write_mask = port_write_mask;",
        "assign zlang_table_write_mask = 4'b1111;",
    ),
    "address-range": (
        ">= $unsigned((32'd8))",
        ">= $unsigned((32'hffffffff))",
    ),
    "address-alignment": (
        "(2'(regbus__request_payload[68:37])) != (2'd0)",
        "(2'(regbus__request_payload[68:37])) < (2'd0)",
    ),
    "clear-on-reset": (
        "zlang_table_read_data <= '0;",
        "zlang_table_read_data <= '0;\n"
        "      zlang_table_cells[0] <= '0;\n"
        "      zlang_table_cells[1] <= '0;",
    ),
    "live-read-address": (
        "assign address = (pending ? saved_addr : zlang_expr_0);",
        "assign address = zlang_expr_0;",
    ),
}


DUAL_PORT = """
import std.storage.core
module RamDut {
    clock clk reset rst
    in a_read,a_write,b_read,b_write : bit
    in a_address,b_address : u1
    in a_write_data,b_write_data : u3
    out a_read_data,b_read_data : u3
    ram : StorageDualPortMemory<T=u3,N=2,AW=1> {
        a_read a_write b_read b_write a_address b_address a_write_data b_write_data
    }
    a_read_data = ram.a_read_data
    b_read_data = ram.b_read_data
}
"""
DUAL_PORT_CONTRACT = """
module contract(input wire logic clk, rst, a_read, a_write, b_read, b_write,
                input wire logic a_address, b_address,
                input wire logic [2:0] a_write_data, b_write_data);
    wire [2:0] a_read_data, b_read_data;
    RamDut dut(.*);

    // Explicit per-address state, with no references to DUT internals.
    reg [2:0] word0, word1, a_expected, b_expected;
    reg started = 0;
    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst) begin
            word0 <= 0;
            word1 <= 0;
            a_expected <= 0;
            b_expected <= 0;
        end else begin
            if (a_write && !a_address) word0 <= a_write_data;
            else if (b_write && !b_address) word0 <= b_write_data;
            if (a_write && a_address) word1 <= a_write_data;
            else if (b_write && b_address) word1 <= b_write_data;

            // Both reads sample the old word on this edge, including when
            // either port writes it. Without read enable the result holds.
            if (a_read) a_expected <= a_address ? word1 : word0;
            if (b_read) b_expected <= b_address ? word1 : word0;
        end
        if (started) begin
            assert(a_read_data == a_expected);
            assert(b_read_data == b_expected);
        end
    end
endmodule
"""


DUAL_PORT_MUTATIONS = {
    "write-first-a": (
        "storage_a_read_data <= storage_cells[a_address];",
        "storage_a_read_data <= a_write ? a_write_data : "
        "((b_write && a_address == b_address) ? b_write_data : storage_cells[a_address]);",
    ),
    "write-first-b": (
        "storage_b_read_data <= storage_cells[b_address];",
        "storage_b_read_data <= (a_write && a_address == b_address) ? a_write_data : "
        "(b_write ? b_write_data : storage_cells[b_address]);",
    ),
    "port-b-wins": (
        "if ((b_write && !((a_write && (a_address == b_address)))))",
        "if (b_write)",
    ),
    "preserve-contents-on-reset": (
        "storage_cells[storage_reset_index] <= '0;",
        "storage_cells[storage_reset_index] <= storage_cells[storage_reset_index];",
    ),
    "preserve-read-data-on-reset": (
        "storage_a_read_data <= '0;",
        "storage_a_read_data <= storage_a_read_data;",
    ),
}


PERIPHERAL_TARGET = """
import std.peripheral.regbus
module RegDut {
    clock clk reset rst
    in reset_active,error : bit
    in read_value : u32
    in req : rv<RegRequest<32,32>>
    out rsp : rv<RegResponse<32>>
    out accept : bit
    bridge : BasicPeripheralTarget32 {reset_active error read_value}
    req -> bridge.request
    bridge.response -> rsp
    accept = bridge.accept
}
"""
PERIPHERAL_TARGET_CONTRACT = """
module contract(input wire logic clk, rst, reset_active, error, req_valid, rsp_ready, req_payload_write,
                input wire logic [31:0] read_value, req_payload_addr, req_payload_wdata,
                input wire logic [3:0] req_payload_wstrb);
    wire req_ready, rsp_valid, accept, rsp_payload_error;
    wire [31:0] rsp_payload_rdata;
    RegDut dut(.*);

    reg started = 0, pending;
    reg [32:0] response;
    wire ready_expected = !reset_active && !pending;
    wire valid_expected = !reset_active && pending;
    wire accept_expected = req_valid && ready_expected;
    always @(posedge clk) begin
        if (!started) assume(rst);
        started <= 1;
        if (rst) begin
            pending <= 0;
            response <= 0;
        end else if (accept_expected) begin
            pending <= 1;
            response <= error ? {1'b1,32'd0} : {1'b0,read_value};
        end else if (rsp_ready && valid_expected) pending <= 0;

        if (started) begin
            assert(req_ready == ready_expected);
            assert(rsp_valid == valid_expected);
            assert(accept == accept_expected);
            if (valid_expected) assert({rsp_payload_error,rsp_payload_rdata} == response);
        end
    end
endmodule
"""


RTL_MUTATIONS = {
    "SramDut": SRAM_MUTATIONS,
    "RamDut": DUAL_PORT_MUTATIONS,
    "RegDut": {"live-response-data": ("32'(saved_value)", "32'(read_value)")},
}


def _replace_once(text: str, before: str, after: str) -> str:
    assert text.count(before) == 1, before
    return text.replace(before, after)


@pytest.mark.skipif(not FORMAL_TOOLS, reason="Yosys/SBY/ABC/Z3 are required")
@pytest.mark.parametrize(
    ("source_path", "top", "source", "contract", "binding", "fault"),
    (
        ("stdlib/dsp/fir.zhl", "FirDut", FIR, FIR_CONTRACT,
         "[0.5, -1.5]", "[0.5, 1.5]"),
        ("stdlib/peripheral/pwm.zhl", "PwmDut", PWM, PWM_CONTRACT,
         "PERIOD=4,DUTY=2", "PERIOD=4,DUTY=1"),
        ("stdlib/coding/secded.zhl", "SecdedDut", SECDED, SECDED_CONTRACT,
         "code ^ mi)", "code ^ mi ^ bitcast<bits<8>>(one))"),
        ("stdlib/stream/core.zhl", "FifoDut", FIFO, FIFO_CONTRACT,
         "assert(output_payload ==", "assert((output_payload ^ 3'd1) =="),
        ("stdlib/soc/memory.zhl", "SramDut", SRAM, SRAM_CONTRACT, "", ""),
        ("stdlib/storage/core.zhl", "RamDut", DUAL_PORT, DUAL_PORT_CONTRACT, "", ""),
        ("stdlib/coding/crc.zhl", "CrcDut", CRC32, CRC32_CONTRACT,
         "32'd3988292384", "32'd3988292385"),
        ("stdlib/peripheral/regbus.zhl", "RegDut", PERIPHERAL_TARGET, PERIPHERAL_TARGET_CONTRACT, "", ""),
    ),
    ids=("fir", "pwm", "secded", "fifo", "soc-sram", "dual-port-memory", "crc32", "peripheral-target"),
)
def test_stdlib_component_proof_and_mutation(
    tmp_path, record_property, source_path, top, source, contract, binding, fault,
):
    compiled = compile_source(source, top=top)
    artifact = emit_artifact(compiled.ir, selected_ir_identity=compiled.selected_ir_identity)
    passed = run(artifact.text, contract, tmp_path / "proof", ProofMode.PROVE)
    assert passed.status is FormalStatus.PROVEN, passed.reason

    if top in RTL_MUTATIONS:
        mutants = {
            name: (_replace_once(artifact.text, *change), contract)
            for name, change in RTL_MUTATIONS[top].items()
        }
    elif top == "CrcDut":
        # Change the reflected polynomial at each emitted byte step.
        assert artifact.text.count(binding) == 8
        mutants = {"wrong-polynomial": (artifact.text.replace(binding, fault), contract)}
    elif top == "FifoDut":
        # Flip an observed bit while leaving the shift-queue reference intact.
        mutants = {"fault": (artifact.text, _replace_once(contract, binding, fault))}
    else:
        # Change the DUT specialization or stimulus without changing the reference.
        mutant = emit_artifact(compile_source(_replace_once(source, binding, fault), top=top).ir)
        mutants = {"fault": (mutant.text, contract)}

    mutation_results = {}
    for name, (rtl, harness) in mutants.items():
        failed = run(rtl, harness, tmp_path / "mutation" / name, ProofMode.BMC)
        assert failed.status is FormalStatus.FAILED, (name, failed.reason)
        assert failed.counterexample is not None, name
        mutation_results[name] = failed.status.value

    record_property("stdlib_source", source_path)
    record_property("stdlib_source_sha256", hashlib.sha256((ROOT / source_path).read_bytes()).hexdigest())
    record_property("stdlib_rtl_sha256", artifact.artifact_hash)
    record_property("stdlib_selected_ir", compiled.selected_ir_identity)
    record_property("stdlib_harness_sha256", hashlib.sha256(contract.encode()).hexdigest())
    record_property("stdlib_tool_versions", json.dumps(dict(passed.tool_versions), sort_keys=True))
    record_property("stdlib_dependencies", json.dumps(dict(artifact.library_dependencies), sort_keys=True))
    record_property("stdlib_recipe_sha256", component_recipe_sha256())
    record_property("stdlib_compiler_sha256", component_compiler_sha256())
    record_property("stdlib_result", passed.status.value)
    record_property("stdlib_mutation_result", FormalStatus.FAILED.value)
    record_property("stdlib_mutations", json.dumps(mutation_results, sort_keys=True))
    formal_input = (tmp_path / "proof" / "contract.v").read_bytes()
    assert formal_input == (artifact.text + contract).encode()
    record_property("stdlib_proof_input_sha256", hashlib.sha256(formal_input).hexdigest())

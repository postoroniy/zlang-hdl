"""Check the reusable SoC fabric and the actual example board compositions."""

from pathlib import Path

import pytest

from zlang import sim
from zlang.simulation_compare import compare_program


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "soc"

STORAGE_PROBE = """
import std.soc.regbus
import std.soc.memory

module StorageProbe {
    clock clk reset rst
    in reset_active, valid, writing, ready : bit
    in address, data : u32
    in mask : bits<4>
    out request_ready, response_valid, error : bit
    out read_data : u32

    window : SocRegRegion32<0x1000,16> {reset_active}
    scratch : SocSram32<4> {reset_active}
    miss : SocRegUnmapped32 {reset_active}
    window.region -> scratch.regbus
    window.next_region -> miss.regbus

    window.upstream.request.valid = valid
    window.upstream.request.payload = RegRequest {addr=address write=writing wdata=data wstrb=mask}
    request_ready = window.upstream.request.ready
    window.upstream.response.ready = ready
    response_valid = window.upstream.response.valid
    read_data = window.upstream.response.payload.rdata
    error = window.upstream.response.payload.error
}
"""


def test_soc_example_completes_and_restarts(tmp_path):
    program = sim.compile(EXAMPLE / "src" / "demo.zhl", top="SocSelfTestBoard")
    events = [{"reset": {"rst": index == 0}, "edges": ["clk"]}
              for _ in range(2) for index in range(35)]
    result = compare_program(program, events, simulator="iverilog",
                             artifact_directory=tmp_path / "rtl", timeout=30)
    for trace in (result.native_trace, result.rtl_trace):
        lights = [row["led"] for row in trace]
        assert lights == ([1] * 25 + [0] * 10) * 2


def test_region_holds_response_through_stall_and_reset_preserves_sram(tmp_path):
    source = tmp_path / "probe.zhl"
    source.write_text(STORAGE_PROBE)
    program = sim.compile(source)
    events = []
    observations = {}

    def issue(*, address=0, data=0, mask=0, valid=0, writing=0, ready=0,
              reset=False, expected=None):
        if expected is not None:
            observations[len(events)] = expected
        events.append({"set": {"address": address, "data": data, "mask": mask,
                               "valid": valid, "writing": writing, "ready": ready,
                               "reset_active": int(reset)},
                       "reset": {"rst": reset}, "edges": ["clk"]})

    issue(reset=True)
    issue(address=0x100C, data=0x11223344, mask=15, valid=1, writing=1,
          expected=(1, 0, 0))
    # A different address during the outstanding write must not redirect it.
    issue(address=0x1010, valid=1, expected=(1, 0, 0))
    issue(ready=1)
    expected_word = 0x11223344
    for lane in range(4):
        expected_word = (expected_word & ~(255 << (lane * 8))) | (0xA5 << (lane * 8))
        issue(address=0x100C, data=0xA5A5A5A5, mask=1 << lane, valid=1, writing=1)
        issue(ready=1)
        issue(address=0x100C, valid=1, expected=(1, expected_word, 0))
        issue(address=0x1010, valid=1, expected=(1, expected_word, 0))
        issue(ready=1)
    issue(address=0x100C, valid=1, expected=(1, expected_word, 0))
    issue(reset=True, expected=(0, None, None))
    issue(expected=(0, None, None))
    issue(address=0x100C, valid=1, expected=(1, expected_word, 0))
    issue(ready=1)
    for address in (0xFFF, 0x1001, 0x1010, 0xFFFFFFFF):
        issue(address=address, data=0, mask=15, valid=1, writing=1,
              expected=(1, 0, 1))
        issue(ready=1)
    issue(address=0x100C, valid=1, expected=(1, expected_word, 0))

    result = compare_program(program, events, simulator="iverilog",
                             artifact_directory=tmp_path / "rtl", timeout=30)
    for trace in (result.native_trace, result.rtl_trace):
        for index, (valid, data, error) in observations.items():
            row = trace[index]
            assert row["response_valid"] == valid, (index, row)
            if valid:
                assert row["request_ready"] == 0, (index, row)
                assert (row["read_data"], row["error"]) == (data, error), (index, row)


@pytest.mark.parametrize("top, module", [
    ("SocBrsConsoleBoard", "console"),
    ("SocFirmwareBrsBoard", "firmware"),
])
def test_brs_console_uart_reads_writes_and_rejects_bad_packets(tmp_path, top, module):
    import importlib.util
    import shutil
    import subprocess

    from zlang.backend.companions import publish_companion_bundle
    from zlang.backend.systemverilog import emit_target_artifact
    from zlang.compiler import compile_file
    from zlang.workspace import update_project_lock

    # Scale the UART clocks and observe the firmware LED during a pass pulse.
    generics = "8,512,5" if top == "SocFirmwareBrsBoard" else "8,512"
    project = tmp_path / "example"
    shutil.copytree(EXAMPLE / "src", project / "src")
    shutil.copyfile(EXAMPLE / "zlang.toml", project / "zlang.toml")
    source = project / "src" / "console_test.zhl"
    source.write_text("""
import soc_demo.%s
module ConsoleTest {
    clock clk reset rst
    in uart_rx : bit
    out uart_tx, led : bit
    board : %s<%s> {uart_rx}
    uart_tx = board.uart_tx
    led = board.led
}
""" % (module, top, generics))
    update_project_lock(project / "zlang.toml")
    result = compile_file(source, top="ConsoleTest")
    product = emit_target_artifact(result.ir, result.implementation_graph,
                                   selected_ir_identity=result.selected_ir_identity)
    (tmp_path / "dut.sv").write_text(product.text)
    publish_companion_bundle(product.companions, tmp_path)
    host = importlib.util.spec_from_file_location("soc_console", EXAMPLE / "console.py")
    client = importlib.util.module_from_spec(host)
    host.loader.exec_module(client)

    cases = [
        (client.request(1, 3), 0, 1),  # Self-test status.
        (client.request(2, 1, 0x40000000), 0, 0x5A),
        (client.request(3, 2, 0x10000000, 0x1234ABCD, 15), 0, 0),
        (client.request(4, 2, 0x10000000, 0, 1), 0, 0),
        (client.request(5, 1, 0x10000000), 0, 0x1234AB00),
        (client.request(6, 1, 0xFFFFFFFC), 1, 0),
    ]
    corrupt = bytearray(client.request(7, 2, 0x10000000, 0, 15))
    corrupt[-1] ^= 1
    cases.extend(((bytes(corrupt), 2, 0),
                  (client.request(8, 1, 0x10000000), 0, 0x1234AB00)))

    transactions = []
    for packet, _, _ in cases:
        sends = " ".join(f"send(8'h{byte:02x});" for byte in packet)
        transactions.append(f"""
        fork
            begin {sends} end
            begin
                for (integer i=0; i<8; i=i+1) begin
                    receive(value);
                    $display("%02x", value);
                end
            end
        join
        repeat(32) @(negedge clk);
        """)
    bench = """
module bench;
    localparam DIV = 8;
    reg clk=0, rst=1, uart_rx=1;
    wire uart_tx, led;
    reg [7:0] value;
    ConsoleTest dut(.clk(clk),.rst(rst),.uart_rx(uart_rx),.uart_tx(uart_tx),.led(led));
    always #5 clk = ~clk;

    task send(input [7:0] byte_value);
        begin
            uart_rx=0; repeat(DIV) @(negedge clk);
            for(integer bit_id=0;bit_id<8;bit_id=bit_id+1) begin
                uart_rx=byte_value[bit_id]; repeat(DIV) @(negedge clk);
            end
            uart_rx=1; repeat(DIV+32) @(negedge clk);
        end
    endtask

    task receive(output [7:0] byte_value);
        begin
            @(negedge uart_tx);
            repeat(DIV + DIV/2) @(negedge clk);
            for(integer bit_id=0;bit_id<8;bit_id=bit_id+1) begin
                byte_value[bit_id]=uart_tx; repeat(DIV) @(negedge clk);
            end
            if(uart_tx !== 1) $fatal(1,"bad UART stop bit");
        end
    endtask

    initial begin
        repeat(3) @(negedge clk);
        rst=0;
        repeat(110) @(negedge clk);
        if(led !== 0) $fatal(1,"self-test did not complete");
""" + "\n".join(transactions) + """
        $finish;
    end
    initial begin #250000; $fatal(1,"UART timeout"); end
endmodule
"""
    (tmp_path / "bench.sv").write_text(bench)
    subprocess.run(["iverilog", "-g2012", "-s", "bench", "-o", "uart.vvp", "dut.sv", "bench.sv"],
                   cwd=tmp_path, check=True, timeout=30, capture_output=True)
    actual = subprocess.check_output(["vvp", "uart.vvp"], cwd=tmp_path, timeout=30, text=True)
    encoded = bytes.fromhex(" ".join(line for line in actual.splitlines() if len(line) == 2))
    assert len(encoded) == 8 * len(cases), actual
    for i, (packet, code, word) in enumerate(cases):
        assert client.reply(encoded[i * 8:(i + 1) * 8], packet[1]) == (code, word)


def test_address_map_matches_example_and_rejects_overlap(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("soc_map", EXAMPLE / "generate_map.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    source = EXAMPLE / "soc.toml"
    regions = generator.read_regions(source)
    outputs = generator.artifacts(regions, EXAMPLE.parents[1] / "stdlib")
    assert outputs["addresses.zhl"] == (EXAMPLE / "src" / "addresses.zhl").read_text()
    assert "SOC_GPIO_OUTPUT UINT32_C(0x40000004)" in outputs["soc.h"]
    assert "SRAM (rw) : ORIGIN = 0x10000000, LENGTH = 0x400" in outputs["memory.x"]
    broken = tmp_path / "bad.toml"
    broken.write_text(source.read_text().replace("0x40000100", "0x40000000"))
    with pytest.raises(ValueError, match="overlapping regions"):
        generator.read_regions(broken)

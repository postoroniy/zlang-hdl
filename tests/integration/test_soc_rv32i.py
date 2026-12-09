"""Independent RV32I retirement and fault checks for the public ZLang core."""

import hashlib
import json
from pathlib import Path

import pytest

from zlang import sim
from zlang.simulation_compare import compare_program


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def core():
    return sim.compile(ROOT / "stdlib/soc/rv32i.zhl", top="SocRv32i")


class BusReplay:
    """Build a fixed stimulus schedule with request and response stalls."""

    def __init__(self, boot):
        self.events = []
        self.expected = {}
        self.edge(reset=True, boot=boot)
        self.edge(boot=boot, expected={"retired": 0, "trapped": 0})
        self.boot = boot

    def edge(self, *, ready=0, valid=0, data=0, error=0, reset=False,
             boot=0, clock=True, expected=None):
        if expected is not None:
            self.expected[len(self.events)] = expected
        self.events.append({
            "set": {"reset_active": int(reset), "boot_address": boot,
                    "bus__request": {"ready": ready},
                    "bus__response": {"valid": valid, "payload": {"rdata": data, "error": error}}},
            "reset": {"rst": reset}, "edges": ["clk"] if clock else [],
        })

    def transaction(self, *, address, data=0, store_mask=0, store_bits=0, fault=0):
        request = {"addr": address, "write": int(bool(store_mask)), "wstrb": store_mask,
                   "wdata_masked": store_bits}
        for _ in range(2):
            self.edge(expected={"bus__request": {"valid": 1, "payload": request},
                                "bus__response": {"ready": 0}, "retired": 0})
        self.edge(ready=1, expected={"bus__request": {"valid": 0},
                                      "bus__response": {"ready": 1}, "retired": 0})
        self.edge(expected={"bus__request": {"valid": 0},
                            "bus__response": {"ready": 1}, "retired": 0})
        self.edge(valid=1, data=data, error=fault)

    def expect_latest(self, **fields):
        self.expected.setdefault(len(self.events) - 1, {}).update(fields)

    def check(self, program, output):
        result = compare_program(program, self.events, simulator="iverilog",
                                 artifact_directory=output, timeout=30)
        for engine, trace in (("native", result.native_trace), ("rtl", result.rtl_trace)):
            for step, expected in self.expected.items():
                row = trace[step]
                for name, value in expected.items():
                    if isinstance(value, dict):
                        prefix = name.replace("__", "_")
                        for member, expected_field in value.items():
                            if member == "payload":
                                for key in ("addr", "write", "wstrb"):
                                    assert row[f"{prefix}_payload_{key}"] == expected_field[key], (
                                        engine, step, key, row, expected_field
                                    )
                                lanes = sum(255 << (i * 8) for i in range(4)
                                            if expected_field["wstrb"] & (1 << i))
                                assert (row[f"{prefix}_payload_wdata"] & lanes
                                        == expected_field["wdata_masked"]), (engine, step, row)
                            else:
                                assert row[f"{prefix}_{member}"] == expected_field, (
                                    engine, step, row
                                )
                    else:
                        assert row[name] == value, (engine, step, name, row[name], value)


def test_retirement_matches_sail_with_bus_stalls(core, tmp_path):
    fixture = ROOT / "tests/fixtures/soc_rv32i"
    oracle = json.loads((fixture / "retirement.json").read_text())
    assert hashlib.sha256((fixture / "isa.S").read_bytes()).hexdigest() == oracle["source_sha256"]
    rows = oracle["rows"]
    replay = BusReplay(boot=0x80000000)
    memory = {}
    for row in rows:
        pc, insn = int(row["pc"], 16), int(row["instruction"], 16)
        replay.transaction(address=pc, data=insn)
        if "memory" in row:
            operation, address, data = row["memory"]
            byte_address, operand = int(address, 16), int(data, 16)
            word = byte_address & ~3
            offset = byte_address & 3
            if operation == "R":
                replay.transaction(address=word, data=memory[word])
            else:
                width = 1 << ((insn >> 12) & 7)
                mask = ((1 << width) - 1) << offset
                bits = ((1 << (8 * width)) - 1) << (offset * 8)
                value = (operand << (offset * 8)) & bits
                replay.transaction(address=word, store_mask=mask, store_bits=value)
                memory[word] = (memory.get(word, 0) & ~bits) | value
        else:
            replay.edge()
        if "trap" in row:
            replay.expect_latest(retired=0, trapped=1, cause=row["trap"], fault_pc=pc)
        else:
            index, value = row.get("rd", (0, "0"))
            replay.expect_latest(retired=1, trapped=0, retired_pc=pc,
                                 retired_instruction=insn, rd_written=int(index != 0),
                                 rd_index=index, rd_value=int(value, 16))
    assert memory == {0x80000100: 0x00800080}
    replay.edge(expected={"retired": 0, "trapped": 1, "cause": 3,
                          "bus__request": {"valid": 0}})
    replay.check(core, tmp_path / "isa")


@pytest.mark.parametrize("instruction,cause,access", [
    (0x00000013, 1, "fetch"),
    (0xFFFFFFFF, 2, None),
    (0x00000073, 11, None),
    (0x00102203, 4, None),        # lw x4,1(x0)
    (0x00002123, 6, None),        # sw x0,2(x0)
    (0x0020006F, 0, None),        # jal x0,2
    (0x00002203, 5, "load"),      # lw x4,0(x0)
    (0x00002023, 7, "store"),     # sw x0,0(x0)
])
def test_faults_halt_without_retirement(core, tmp_path, instruction, cause, access):
    replay = BusReplay(boot=0x80000000)
    replay.transaction(address=replay.boot, data=instruction, fault=int(access == "fetch"))
    if access in ("load", "store"):
        replay.transaction(address=0, fault=1, store_mask=15 if access == "store" else 0)
    elif access != "fetch":
        replay.edge()
    replay.expect_latest(trapped=1, retired=0, cause=cause, fault_pc=replay.boot)
    replay.edge(expected={"trapped": 1, "retired": 0, "bus__request": {"valid": 0}})
    replay.edge(reset=True, expected={"trapped": 0, "retired": 0})
    replay.check(core, tmp_path / "fault")


def test_bare_metal_firmware_checks_sram_and_lights_led(tmp_path):
    program = sim.compile(ROOT / "examples/soc/src/firmware.zhl", top="SocFirmwareBoard")
    events = [{"reset": {"rst": index == 0}, "edges": ["clk"]}
              for _ in range(2) for index in range(110)]
    result = compare_program(program, events, simulator="iverilog",
                             artifact_directory=tmp_path / "boot", timeout=30)
    for trace in (result.native_trace, result.rtl_trace):
        lights = [row["led"] for row in trace]
        first = lights[:110].index(0)
        assert 50 <= first <= 100
        assert lights == ([1] * first + [0] * (110 - first)) * 2


def test_firmware_boot_led_distinguishes_boot_error_and_pass(tmp_path):
    import shutil

    from zlang.workspace import update_project_lock

    example = ROOT / "examples/soc"
    project = tmp_path / "example"
    shutil.copytree(example / "src", project / "src")
    shutil.copyfile(example / "zlang.toml", project / "zlang.toml")
    source = project / "src" / "led_test.zhl"
    source.write_text('''
import soc_demo.firmware
module LedTest {
    clock clk reset rst
    in finished, passed : bit
    out led : bit
    pattern : SocFirmwareBootLed<2> {finished=finished passed=passed}
    led = ~pattern.lit
}
''')
    update_project_lock(project / "zlang.toml")
    program = sim.compile(source)
    events = []
    expected = []
    for (finished, passed), ticks in (
        ((0, 0), "01010101010101010101010101010101"),
        ((1, 0), "01010101010101011010000000000000"),
        ((1, 1), "01010101010101010000111100001111"),
    ):
        for edge in range(64):
            events.append({
                "set": {"finished": finished, "passed": passed},
                "reset": {"rst": edge == 0}, "edges": ["clk"],
            })
            expected.append(1 - int(ticks[edge // 2]))
    result = compare_program(program, events, simulator="iverilog",
                             artifact_directory=tmp_path / "led", timeout=30)
    for trace in (result.native_trace, result.rtl_trace):
        assert [row["led"] for row in trace] == expected


def test_reset_clears_register_validity_and_reloads_boot_address(core, tmp_path):
    replay = BusReplay(boot=0x80000000)
    replay.transaction(address=replay.boot, data=0xFF900093)  # addi x1,x0,-7
    replay.edge(expected={"retired": 1, "rd_written": 1, "rd_index": 1, "rd_value": 0xFFFFFFF9})
    replay.edge(reset=True)
    replay.edge(boot=0x80000200)
    replay.transaction(address=0x80000200, data=0x00008133)  # add x2,x1,x0
    replay.edge(expected={"retired": 1, "rd_written": 1, "rd_index": 2, "rd_value": 0})
    replay.check(core, tmp_path / "reset")

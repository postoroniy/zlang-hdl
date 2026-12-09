# Small RegBus SoC and RV32I

The current public source includes a single-clock SoC kit and a bare-metal
RV32I firmware example. See the [source walkthrough](../examples/soc/README.md). These examples use the checkout compiler and
standard library.

## Connect the fabric

| Import | Components |
| --- | --- |
| `std.soc.regbus` | `SocRegRegion32` and the terminal `SocRegUnmapped32` |
| `std.soc.memory` | Initialized `SocRom32` and byte-write `SocSram32` |
| `std.peripheral.gpio`, `std.peripheral.timer` | RegBus32 GPIO and timer |
| `std.soc.rv32i` | Single-request `SocRv32i` core |

Connect regions explicitly with RegBus role-to-role arrows. A region accepts
an aligned, power-of-two byte window, rebases the request address and retains
the chosen responder through backpressure until its reply is consumed.
Terminate the chain with the unmapped-address responder. The design permits
one outstanding request. SRAM and ROM use word-aligned local byte addresses.
SRAM preserves contents across reset and applies each byte strobe separately.
ROM writes and invalid addresses return a bus error.

The example generator reads `examples/soc/soc.toml` and typed CSR exports.
It produces an address map for ZLang, C and the linker. The fabric wiring is
ordinary ZLang. The default map places ROM at `0x00000000`, SRAM at
`0x10000000`, GPIO at `0x40000000` and timer at `0x40000100`.
Update the project lock after changing sources.

## Boot the RV32I example

The in-order core fetches and accesses data over the same RegBus port. The
example uses little-endian byte lanes, checks access alignment, and halts on
a trap with its cause and fault PC held until reset. It provides a small
bare-metal environment without privileged trap handling, interrupts or caches.

The ROM firmware boots, sets up a stack, writes a word, changes one byte,
checks the resulting word and records success in GPIO. The expected exit is
`ecall` with cause 11. A failed byte-lane check uses `ebreak`.

Build from the repository root with the verified `FPGA_MANIFEST` described in
[FPGA builds](fpga-builds.md#reproducible-tools-and-invocation). Choose the
source `examples/soc/src/firmware.zhl` and the exact board and top below.

| Board profile | Firmware top | Result indication |
| --- | --- | --- |
| `brs-100-gw1nr9-r1.0` | `SocFirmwareBrsBoard` | Active-low LED and UART |
| `epm11-r1.0` | `SocFirmwareBoard` | Portable active-low success output |
| `orangecrab-r0.2-25f` | `SocFirmwareOrangeCrabBoard` | Active-low red LED |

```sh
.venv/bin/zlang fpga examples/soc/src/firmware.zhl --top SocFirmwareBrsBoard \
  --board brs-100-gw1nr9-r1.0 --adapt-reset \
  --toolchain-manifest "$FPGA_MANIFEST" --output build/rv32i-brs
```

BRS and OrangeCrab r0.2 keep the LED off in reset, flash at 4 Hz during
boot, and switch to 1 Hz on success or two short flashes on error. Use the
board's programming method with its exact revision and image layout.
The EPM11 LED2 hardware check used a separate active-high indicator with
DONE configured as GPIO. The portable firmware top exposes the success
condition for that wrapper.

## Read firmware status over UART

On BRS-100, the console owns RegBus after the CPU halts. Use the board's
USB serial interface `01`, 115200 baud, 8N1 and 1 ms between transmitted
bytes. The helper sends one checked frame and waits for the reply.

```sh
python3 examples/soc/console.py --port "$BRS_PORT" status
python3 examples/soc/console.py --port "$BRS_PORT" read 0x100003f0
```

Expect success and SRAM word `0x11228944` for the default firmware and map.

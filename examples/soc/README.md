# A small SoC in ZLang

This example uses one clock and one outstanding RegBus request. The ZLang
topology in [fabric.zhl](src/fabric.zhl) connects an initialized ROM, a
byte-write SRAM, GPIO and a timer. A scripted bus master runs a power-on
self-test after reset. BRS-100 also has a live host console.

The reusable library modules are `std.soc.regbus` and `std.soc.memory`.
A region forwards a matching request with the byte address rebased to zero
and holds that choice until its response is consumed. Chain regions and end
with `SocRegUnmapped32`. The ROM and SRAM require word-aligned local
addresses. SRAM byte strobes apply individually and reset preserves its
contents. ROM writes and unmapped or invalid requests return a bus error.

## Source files

- [Address constants and mapped fabric](src/addresses.zhl)
- [RV32I ROM image](src/boot_image.zhl)
- [BRS UART console and requester handoff](src/console.zhl)
- [RegBus self-test](src/demo.zhl)
- [SoC fabric](src/fabric.zhl)
- [RV32I firmware and board tops](src/firmware.zhl)

## Address map

| Region | Base | Bytes | Contents |
| --- | --- | ---: | --- |
| ROM | `0x00000000` | 256 | Read-only image |
| SRAM | `0x10000000` | 1024 | Byte-write scratch memory |
| GPIO | `0x40000000` | 256 | Input, output and enable registers |
| Timer | `0x40000100` | 256 | Count, control and period registers |

Edit [soc.toml](soc.toml) to change the address map. The generator reads
register offsets from typed CSR exports and produces ZLang constants, an
address-only specialization of the handwritten fabric, a C header, a linker
memory include and a JSON map. ROM image producers must match the selected
ROM word count. Rebuild the example lock when any ZLang source changes.

```sh
PYTHONPATH=. .venv/bin/python examples/soc/generate_map.py --output build/soc-map
cp build/soc-map/addresses.zhl examples/soc/src/addresses.zhl
.venv/bin/zlang lock update --project examples/soc/zlang.toml
```

## Build and run the board self-test

Use the [pinned FPGA toolchain](../../docs/fpga-builds.md#reproducible-tools-and-invocation).
From the repository root, set `FPGA_MANIFEST` to its verified manifest path.
Use a fresh build directory for each invocation.

```sh
.venv/bin/zlang fpga examples/soc/src/console.zhl --top SocBrsConsoleBoard \
  --board brs-100-gw1nr9-r1.0 --adapt-reset \
  --toolchain-manifest "$FPGA_MANIFEST" --output build/soc-brs
.venv/bin/zlang fpga examples/soc/src/demo.zhl --top SocSelfTestBoard \
  --board epm11-r1.0 --adapt-reset \
  --toolchain-manifest "$FPGA_MANIFEST" --output build/soc-epm11
.venv/bin/zlang fpga examples/soc/src/demo.zhl --top SocSelfTestBoard \
  --board orangecrab-r0.2-25f --adapt-reset \
  --toolchain-manifest "$FPGA_MANIFEST" --output build/soc-orangecrab
```

The explicit physical reset adapter inverts the board's active-low reset for
the active-high synchronous core. On BRS-100, S2 asserts reset in the
adapter immediately and release passes through a two-flop synchronizer.
The BRS-100 S2 and LED pins use LVCMOS18, while the oscillator and UART use
LVCMOS33. The build receipt binds the wrapper and any ROM
image to the bitstream. After a separate SRAM load on the matching board,
press and release FPGA reset. The LED lights on successful completion.

## BRS live register console

After the scripted master retires its last response, the UART console owns
the bus until reset. Select the BRS USB serial interface `01` using its stable
path under `/dev/serial/by-id/`. Requests use 115200 baud, 8N1, and 1 ms spacing
between bytes. Each command sends one frame and waits for the checked reply.

```sh
python3 examples/soc/console.py --port "$BRS_PORT" status
python3 examples/soc/console.py --port "$BRS_PORT" read 0x40000000
python3 examples/soc/console.py --port "$BRS_PORT" write 0x10000000 0x11223344
python3 examples/soc/console.py --port "$BRS_PORT" write 0x10000000 0xaa --mask 1
python3 examples/soc/console.py --port "$BRS_PORT" read 0x10000000
```

The final read should return `0x112233aa`. Request frames contain sync
`a5`, sequence, opcode, little-endian address and data, a byte-enable
mask, and an XOR check over all intervening bytes. Replies contain sync
`5a`, sequence, status, a little-endian word and the same kind of XOR check.
The host checks the reply and reports bad framing, bus errors or timeouts.
Writes are never automatically retried.

## Boot the RV32I example

The ZLang CPU in `std.soc.rv32i` uses one outstanding RegBus transaction
for instruction fetches and data access. It executes RV32I in order.
The core handles little-endian byte lanes and traps on misaligned word or
halfword accesses. The fetch address must be word aligned. A trap holds its
cause and fault PC until reset. This bare-metal environment ends an
`ecall` by halting with cause 11. It has no privileged trap handlers,
interrupts, caches or optional ISA extensions.

The assembly starts in ROM, sets up the stack in SRAM, writes a word,
overwrites one byte and checks the resulting word. On success it writes
the GPIO result and issues `ecall`. On a mismatch it issues `ebreak`.
The portable EPM11 firmware top drives its output low on success. The
separately checked EPM11 LED2 indicator used active-high drive, the DONE pad
configured as GPIO, and the vendor pull-up on reset pad 3. Its fast-to-slow
pattern requires that board-specific wrapper and packing configuration.
On BRS-100 and OrangeCrab r0.2 the LED is off in reset and flashes at 4 Hz for at least
two seconds after release. It continues at 4 Hz while the core runs,
gives two short flashes every two seconds after an error, and blinks at
1 Hz after a pass.

On BRS the same UART console takes over when the processor halts. Use
`status` to check the outcome and read the stack word at `0x100003f0`
with the default map. Its expected value is `0x11228944`.

The checked-in portable ROM producer is generated from the flat code
section. For this relocation-free sample, assemble with a Clang that
has a RISC-V target and use LLVM objcopy. Use the generated linker
regions with a RISC-V linker when adding separately linked sections.

```sh
PYTHONPATH=. .venv/bin/python examples/soc/generate_map.py --output build/soc-map
clang --target=riscv32-unknown-elf -march=rv32i -mabi=ilp32 \
  -Ibuild/soc-map -c examples/soc/start.S -o build/soc-map/boot.o
readelf -r build/soc-map/boot.o   # The object must contain no relocations.
llvm-objcopy -O binary --only-section=.text \
  build/soc-map/boot.o build/soc-map/boot.bin
PYTHONPATH=. .venv/bin/python examples/soc/rom_image.py build/soc-map/boot.bin \
  --output examples/soc/src/boot_image.zhl
.venv/bin/zlang lock update --project examples/soc/zlang.toml
```

Use `examples/soc/src/firmware.zhl` as the source in the board build commands
above. Select `SocFirmwareBrsBoard` for BRS and `SocFirmwareBoard` for EPM11.

Build the OrangeCrab ECP5-25F r0.2 demo for its 48 MHz oscillator, active-low
red LED and synchronized reset release. The J17 button is externally pulled
up to 1.35 V and uses the `SSTL135_I` input standard:

```sh
.venv/bin/zlang fpga examples/soc/src/firmware.zhl --top SocFirmwareOrangeCrabBoard \
  --board orangecrab-r0.2-25f --adapt-reset \
  --toolchain-manifest "$FPGA_MANIFEST" --output build/rv32i-orangecrab-r02
```

This produces an external-JTAG bitstream (`design.bit`). The firmware tests
the SoC's on-chip SRAM. Its result appears on the red LED.

The [retirement fixture](../../tests/fixtures/soc_rv32i/isa.S) exercises
arithmetic, shifts, jumps, branches, byte and halfword accesses and a
breakpoint. The regression compares native and emitted RTL to a trace
captured from Sail RISC-V 0.16. It drives the two engines with the same
delayed bus responses and separately tests alignment and access faults.
See the [RV32I specification](https://docs.riscv.org/reference/isa/v20260120/unpriv/rv32.html)
for the base ISA.

```sh
.venv/bin/python -m pytest -q tests/integration/test_soc_example.py \
  tests/integration/test_soc_rv32i.py
```

# Project export

`zlang export` prepares a standalone project through a concrete Python format
wrapper. The initial format is `tiny-tapeout`, implemented by
`zlang.export_formats.tiny_tapeout.prepare_project`. This is a source-checkout
feature; it does not change the published a24 downloads.

Use [a trusted external Python wrapper](#trusted-python-wrappers) when you
want your own packaging logic. The compile option `--export` accepts a
Python file. The built-in command `zlang export` accepts a format name.
Both use the selected project's mappings. Only the built-in format performs
the Tiny Tapeout checks described below.

## Counter example

Create a project directory with the source below saved as `src/counter.zhl`
and the complete TOML profile in the next section saved as `zlang.toml`.
With this checkout's environment activated, run from that project directory:

```sh
zlang lock update --project zlang.toml
zlang export src/counter.zhl \
  --format tiny-tapeout \
  --project zlang.toml \
  --profile tt \
  --output build/counter-export
```

```zlang
module tt_um_counter {
    clock clk
    async reset rst_n @clk { polarity active_low release externally_synchronized }
    in ena:bit
    in ui_in,uio_in:u8
    out uo_out,uio_out,uio_oe:u8
    reg count:u8=0
    when ena { count <- truncate<8>(count + 1) }
    uo_out=count
    uio_out=ui_in ^ uio_in
    uio_oe=0
}
```

The output directory must not exist. Export does not overwrite or resume an
earlier attempt. A failed preparation retains `receipt.json` with the terminal
error; it is not a completed project.

The command calls the ordinary public compiler and its selected mappings, emits
Direct SystemVerilog, then invokes the Python wrapper. There is no project
Python plugin loader, second elaborator or separate language backend. The
wrapper can also be called directly with already compiled/emitted products;
the CLI/direct-wrapper regression checks their identical generated files.

## Project profile

Use the existing `zlang.toml` and `zlang.lock`. Export does not update the lock.
After an intentional source/mapping change, use `zlang lock update --project
path/to/zlang.toml` before export.

```toml
schema = 1
[project]
name = "example.tiny_tapeout"
version = "1"
source-root = "src"

[profiles.tt]
backend = "systemverilog"
backend-mode = "required"

[profiles.tt.platform.clocks.clk]
period-ns = 20.0

[profiles.tt.export]
format = "tiny-tapeout"
title = "Example counter"
author = "Project author"
description = "An independent counter with a portable pin interface"
tiles = "1x1"

[profiles.tt.export.pinout]
"uo[0]" = "Counter bit 0"
```

Export metadata is parsed separately from implementation policy. It cannot
change arithmetic, native behavior, reset semantics or implementation admission.
Only the selected profile is validated. Unknown export fields/formats fail.

## Tiny Tapeout boundary

The source top must already have the physical Tiny Tapeout interface:

| Port | Direction | Width |
| --- | --- | ---: |
| `clk`, `rst_n`, `ena` | input | 1 each |
| `ui_in`, `uio_in` | input | 8 each |
| `uo_out`, `uio_out`, `uio_oe` | output | 8 each |

The top name starts with `tt_um_`. `uio_oe` is active high. The initial wrapper
requires one clock, `clk`, and asynchronous active-low `rst_n`; the source owns
its reset release contract. No reset conditioning or CDC logic is inserted.
No hardware wrapper is synthesized around a differently shaped source top.

The selected platform clock supplies both SDC and flow timing metadata. Its
period must describe an exact integer frequency in Hz for `info.yaml`.
Reset recovery/removal is not hidden by a false path. Multi-clock/pad aliases,
generated clocks, IO-delay constraints and initialized ROM companion export are
not qualified in this initial format.

ABI and metadata reference:
[official IHP template, pinned revision](https://github.com/TinyTapeout/ttihp-verilog-template/tree/3b87b05b738e62103995470f655c4d218d6407fb).
The exporter creates project inputs, not a copy of the template's hosted jobs.
Use the chosen shuttle's official flow and precheck for submission.

## SRAM mappings and topology

SRAMs use the existing
[project-defined physical mappings](hierarchy-protocols.md). Export adds no
new RAM semantics or mapping admission. An executable semantic model remains
required by those public mappings. Physical HDL can contain a macro black box;
that declaration does not establish functional equivalence.

Exported HDL must be self-contained. The initial format rejects `include`
directives and file/system operations such as `$readmemh`, `$readmemb` and
`$fopen`, including those in macro definitions or inactive branches. Macro token
pasting is also outside this bounded admission because it can construct a hidden
dependency. Comments, quoted messages, ordinary local macros and declared black
boxes remain supported. Inline required definitions and constant initialization
in the project's locked HDL sources; export does not resolve ambient files or
silently copy unpinned dependencies.

When mappings are emitted, the selected export table must additionally contain:

```toml
physical-manifest = "physical.json"
physical-manifest-sha256 = "REPLACE_WITH_THE_64_HEX_SHA256_OF_PHYSICAL_JSON"
```

Add these keys directly to `[profiles.tt.export]`, before any child table.
Pass `--pdk-root /path/to/physical/assets` to export. The JSON is an explicit,
hash-bound physical contract, not an inferred bank-count formula.

```json
{
  "schema": "zlang-physical-views-v1",
  "pdk": "ihp-sg13cmos5l",
  "tiles": "2x2",
  "floorplan": {
    "path": "tt_block_2x2_pgvdd.def",
    "sha256": "b823a2c21d2fb04d53ca875226631904dc7a5d994560b763780203b07ae4ef01"
  },
  "macros": {
    "ram": {
      "cell": "YourSramCell",
      "width": 16,
      "depth": 256,
      "leaf-path": "storage",
      "corner": "nom_typ_1p20V_25C",
      "views": {
        "lef": {"path": "sram.lef", "sha256": "REPLACE_WITH_LEF_SHA256"},
        "lib": {"path": "sram.lib", "sha256": "REPLACE_WITH_LIB_SHA256"},
        "gds": {"path": "sram.gds", "sha256": "REPLACE_WITH_GDS_SHA256"},
        "cdl": {"path": "sram.cdl", "sha256": "REPLACE_WITH_CDL_SHA256"}
      },
      "power": {"VPWR": ["VDD!", "VDDARRAY!"], "VGND": ["VSS!"]},
      "instances": {
        "memory0": {"location": [3.36, 3.78], "orientation": "FS"}
      }
    }
  }
}
```

This JSON illustrates the schema; its cell, dimensions, coordinates, power pins
and hashes must be supplied from the actual mapping/views. It is not an approved
macro configuration. `ram` references the selected external mapping name;
`memory0` is the source instance path below the top. `$top` selects a mapped
root. Arrays retain their source indices in this key.

The physical path to the mapping's emitted instance is compiler-owned. An empty
`leaf-path` means the mapped physical module is itself the SRAM cell. Otherwise
`leaf-path` names the SRAM inside that opaque HDL wrapper. Those internal HDL
paths are declared during preparation and verified against actual cells only
by the synthesis gate.

Checks include:

- Exact selected mapping/instance sets, distinct physical paths and binding
  identities. Missing/extra instances fail; zero SRAM is a valid project.
- Typed memory width/depth, full per-port/reset/collision inventory and locked
  physical source identity. Width/depth metadata alone does not prove macro
  behavior or its actual capacity.
- Asset digests and paths confined to their declared roots. In-root PDK
  symlinks are allowed; path escapes are rejected.
- Named cells in LEF/Liberty/GDS/CDL, positive LEF dimensions and declared
  supply pins. Liberty supplies and their polarities belong to the unique
  selected cell; nominal PVT belongs to its enclosing library. Unrelated cells
  cannot supply missing pins or introduce extra ones into that contract. These
  bounded inspections do not replace foundry view validation,
  extraction, LVS or DRC.
- The exact official DEF for the selected tile, finite coordinates, N/FS
  orientation, outline bounds and nonoverlapping macro placements.
- Explicit SRAM corner selection and nominal process/voltage/temperature from
  Liberty; mismatched SRAM PVTs or a contradictory numeric corner label fail.
  This does not qualify compatibility with
  standard-cell timing libraries or establish signoff/MMMC coverage.

The initial physical adapter is IHP CMOS5L. Floorplans are pinned to
[TT support-tools](https://github.com/TinyTapeout/tt-support-tools/tree/1ab70c74e39f9212ceaacd655900aeb3f696b928/tech/ihp-sg13cmos5l/def).
Different mappings may use different SRAM cells. Two mappings of one cell,
automatic banking/splitting/packing, non-memory hard macros and arbitrary
technology adapters are not supported by this first physical descriptor.

The output includes views and explicit power-connection configuration. No
experimental PDN plugin or disabled physical check is copied from a project.
For macros needing custom power-grid construction, such as the
[official CMOS5L SRAM example](https://github.com/TinyTapeout/ttihp-cmos5l-sram-example),
the required reviewed technology-specific PDN work and acceptance remain
separate. A prepared export does not claim that its power network is connected.

## Optional synthesis check

Add both options to a fresh export invocation:

```sh
--synthesize --toolchain-manifest /path/to/pinned-toolchain.json
```

This reuses the existing strict `zlang-fpga-toolchain-v1` OSS suite admission.
The manifest must match the complete pinned executable/library inventory; an
ambient `yosys` or modified installation is not substituted. The actual Yosys
child retains a 30-second deadline and the existing bounded cleanup owner.

The synthesis gate performs HDL elaboration, process/memory lowering and an
exact hierarchical cell-path/type comparison. Yosys `check -assert` rejects
structural errors, including undriven signals; declared macro black boxes remain
allowed. The gate also rejects lost, extra, replaced and undeclared opaque
macros. It does not run technology mapping of standard cells, placement, routing, timing signoff or hardware programming.

## Products and evidence levels

The prepared directory contains `src/project.sv`, `src/config.json`,
`src/timing.sdc`, `info.yaml`, `docs/info.md`, `backend-artifact.json` and
`receipt.json`, plus physical views and the explicit descriptor when requested.
An ordinary project `LICENSE` is copied unchanged when present. Ensure the
rights and notices for any supplied physical assets permit their intended use.

| Receipt state | Established result |
| --- | --- |
| `prepared` | Compiler products, format contract and requested physical input checks completed |
| `synthesis_checked` | Real Yosys execution completed and the exact macro topology matched |
| `failed` / `unavailable` | A required preparation/execution did not complete; inspect the terminal error and stage logs |

Receipts retain compiler source identity, source/dependency hashes, selected IR,
artifact and output hashes, typed mapped instances, declared macros and actual
tool/stage results. Launch failures retain logs and terminal synthesis status;
failed attempts never remain `RUNNING`. Physical equivalence remains
`UNVERIFIED`; routing, signoff, PDN and hardware executions are recorded separately as not run.

Synthetic regressions cover one-cycle 1RW old-collision memory. They do not
qualify a foundry SRAM, a 2RW configuration or every mapping shape accepted by
the compiler. The ordinary external-mapping qualifications remain applicable
only to their own recorded models/configurations.

## Replay checks

With the pinned EDA tools and the matching native runtime available:

```sh
python -m pytest -q tests/integration/test_project_export.py \
  tests/integration/test_project_export_execution.py
```

These are small standalone controls, with no application-project inputs.
Missing execution tools fail with an explicit `UNAVAILABLE` diagnostic. The
actual-RTL reference uses independent old-state memory equations, depth 8 and
30-second formal limits; changing old collision to new must produce a
counterexample.

## Trusted Python wrappers

On Linux, you can package the compiler's Direct SystemVerilog output with a
Python file you have reviewed. This source-checkout feature runs code in the
compiler process with your user privileges. **There is no sandbox.** Review
imports and external commands as well as the script. A hash pins the script
alone. Normal compilation, project metadata and the built-in Tiny Tapeout
command never select this hook automatically.

For the counter project above, save this file as `wrappers/package.py`.

```python
ZLANG_EXPORT_API = 1

def export(*, ir, artifact, project, profile, output, argv, wrapper_sha256):
    output.mkdir()
    if argv == ["--write-top"]:
        (output / "top.txt").write_text(ir.name, encoding="utf-8")
    (output / "design.sv").write_bytes(artifact.text.encode("utf-8"))
    for image in artifact.companions:
        path = output / image.logical_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image.text.encode("ascii"))
```

With the lock up to date, run the following command from the project root.

```sh
zlang src/counter.zhl --project zlang.toml --profile tt \
  --export wrappers/package.py --output build/counter-package -- --write-top
```

The example passes `["--write-top"]` to the wrapper, which writes the
selected module name to `top.txt`. Use a fresh output path. Add `--wrapper-sha256 HEX` with the reviewed
lowercase SHA-256 before the optional `--` separator to reject other script
bytes before execution. Only arguments after the separator enter `argv`.
The wrapper filename stem must be a Python identifier. Symlinked wrapper
paths and symlinked output parents are rejected.

API v1 is the default. The keyword names above are the call contract.
`ir` is the selected module and `artifact` is the same `BackendArtifact`
produced by ordinary emission, including selected project mappings.
`project` is the absolute manifest path, `profile` the selected name and
`wrapper_sha256` the digest of the executed bytes. Use relative references
inside the package. The wrapper creates `output`, a temporary sibling of the
requested directory, and returns normally with `None`. It must finish all
writes before returning. Store logs as files in the package.

Include at least one unchanged UTF-8 copy of the emitted HDL with a `.sv`
or `.v` suffix and preserve companion paths and bytes. Only regular files
and directories are accepted. ZLang reserves `zlang-export.json` for its
receipt, including compiler, input, wrapper, argument and output identities.
It rechecks inputs and publishes the directory atomically without replacing
an existing destination. Exceptions, explicit process exits via `SystemExit`
and missing RTL fail the command. Wrapper side effects outside the staging
directory cannot be rolled back. A receipt records packaging only and makes
no claim about synthesis, timing or signoff.

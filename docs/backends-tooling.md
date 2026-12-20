<a id="reference-generate-systemverilog"></a>
# Generate SystemVerilog

Write the selected top to an explicit file:

```sh
mkdir -p build
zlang design.zhl --top Top --systemverilog build/Top.sv
```

The command writes only the requested artifact and keeps stdout empty.
Diagnostics and `--verbose` progress messages go to stderr. A bare
`zlang design.zhl --top Top` invocation writes SystemVerilog to stdout, which is
convenient for a pipe but less suitable for a reproducible project script.

Use `--check` when no RTL should be created:

```sh
zlang design.zhl --top Top --check
```

To check the selected specialization before publishing its RTL, enable
Verilator lint on the compile command.

```sh
zlang design.zhl --top Top --systemverilog build/Top.sv --verilator-lint
```

The compiler checks the staged RTL, companion files and any requested SVA
sidecar. A missing Verilator, a warning or a tool error fails the command
before it publishes the staged files. Ordinary compilation works without
Verilator. Run this check again for each supported target and specialization.

Project profiles can select a target and clock constraint:

```sh
zlang top.zhl --profile release \
  --systemverilog build/Top.sv \
  --constraints-xdc build/Top.xdc \
  --constraints-sdc build/Top.sdc
```

Generated RTL preserves declared widths, signedness, reset modes, hierarchy,
and protocol behavior. Unsupported combinations stop with a diagnostic rather
than emitting a partial module. Public port names are stable; private helper
names are not a source-language interface and should not be referenced by user
code.

## Package RTL with an external Python wrapper

Use `--systemverilog` for a single RTL file. For a project-specific layout,
the Linux source checkout can pass the selected module and emitted RTL
directly to a Python function. The compiler renders once, including the
profile's external mappings. A wrapper can add a board top, scripts or
constraints alongside the unchanged design.

**Review the Python file and its imports first.** The wrapper runs inside
the compiler with your user privileges. There is no sandbox. A project
manifest alone cannot activate it. The published a24 binaries predate
this option.

In a locked project with a `demo` profile, create a `wrappers` directory
beside `zlang.toml`. Save this file as `wrappers/package.py`.

```python
ZLANG_EXPORT_API = 1

def export(*, ir, artifact, project, profile, output, argv,
           wrapper_sha256):
    output.mkdir()
    if argv == ["--write-top"]:
        (output / "top.txt").write_text(ir.name, encoding="utf-8")
    (output / "design.sv").write_bytes(artifact.text.encode("utf-8"))
    for image in artifact.companions:
        path = output / image.logical_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image.text.encode("ascii"))
```

Run this from the project root with a fresh destination.

```sh
zlang src/top.zhl --project zlang.toml --profile demo \
  --export wrappers/package.py --output build/package -- --write-top
```

Only arguments after `--` reach `argv`. The example writes the top name to
`top.txt` and preserves any ROM images at their logical paths. To pin the
reviewed script, add `--wrapper-sha256 HEX` before `--`. The compiler checks
the lowercase SHA-256 of the script bytes before executing them. Imported
modules and external tools require their own checks.

The wrapper receives the absolute manifest path as `project`, the selected
profile name, and the script digest as `wrapper_sha256`. It creates
`output` at a temporary path and returns `None`. Use relative paths within
the package. ZLang checks the emitted RTL, companions and input hashes,
writes `zlang-export.json`, then renames the directory without replacing
an existing destination. Changes outside that directory cannot be undone.

For the built-in Tiny Tapeout flow, use a profile with an export table
and run `zlang export` with `--format tiny-tapeout`. That command supplies
its own wrapper and physical checks. A custom package receipt alone
establishes neither successful synthesis nor physical signoff.

<a id="reference-vendor-fpga-debug-taps"></a>
## Connect to vendor FPGA debug tools

Use `Tee<T>` or `RvTee<T>` from `std.stream.composition` to expose observation
values through explicitly declared debug outputs. A direct wire assignment is
also sufficient. Put the generated ZLang module inside your board-level HDL
wrapper: its debug ports then become internal nets connected to Vivado ILA or
selected in Quartus Signal Tap, without additional package pins.

The [complete vendor example](../examples/fpga_debug/README.md) includes runnable
ZLang/JSONL and AMD/Intel wrappers. Vivado/Quartus own debug-core generation,
trigger/capture settings, programming and acquisition. Select a suitable sample
clock and apply vendor preservation settings; a `tee` is only wiring and adds
no CDC, storage or capture engine. Functional logical equivalence does not
guarantee unchanged fanout, resource use or routed timing. Vendor project and
board qualification are separate from native/Direct-SV passthrough checks.

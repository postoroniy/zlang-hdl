---
name: zlang-hdl
description: Implement, review, debug, compile, optimize, and verify ZLang HDL projects and compiler changes. Use for .zhl source, stdlib, direct SystemVerilog, formal verification, implementation intent, DSP/pipeline planning, or standards-based hardware conversion. Do not use this skill to invent syntax, revive Clash, or treat estimates and bounded checks as proof.
---

# ZLang HDL

Use the checked-out compiler as executable authority. ZLang is an exact typed
hardware language. Its semantics come from backend-independent typed IR, not
from generated RTL or a historical design document. Direct SystemVerilog is the
only production backend; Clash and executable retired cross-backend equivalence are retired.

The productive loop is:

```text
bounded hardware contract
  -> repository context
  -> closest supported ZLang pattern
  -> smallest source/compiler change
  -> semantic, RTL, oracle, and applicable formal evidence
  -> one completed slice or one minimized blocker
```

## Establish the workspace

Start at the Git root and preserve all existing changes:

```sh
git rev-parse --show-toplevel
git status --short
git rev-parse --short HEAD
```

Read the applicable `AGENTS.md` before acting. Never assume a clean tree and
never discard, overwrite, stage, commit, or publish unrelated work.

For ordinary setup use `make install`; for compiler tests use
`make venv PYTHON_PROFILE=dev`, and for release/audit work use `make venv`.
The [installation guide](../../../docs/installing-toolchain.md#reference-installing-toolchain-python-dependency-profiles)
owns additive profiles and the optional `formal` extra. Use the current
checkout's pins; dependencies alone are not proof evidence.

## Authority and documentation routing

Use this order:

1. the user's current request and applicable `AGENTS.md`;
2. grammar, typed semantics, validators, and passing tests in this checkout;
3. `zlang/public_capabilities.py` and the language reference's support matrix;
4. `docs/language-quick-reference.md` and the relevant topic guide;
5. compiling examples and source-authored `stdlib/**/*.zhl`;
6. editor grammar only for lexical behavior.

For model-independent repository practice, start with
[`AI_GUIDE.md`](../../../AI_GUIDE.md). The guide is shared by all coding
assistants; this skill adds Qwen discovery and task routing rather than a
second language specification.

Before writing `.zhl`, read the shared
[quick reference](../../../docs/language-quick-reference.md): operator scopes,
exact conversions, enum boundaries, state, intent, simulation and commands.
Use the [Language Reference](../../../docs/language-reference.md) for semantics,
the [Standard Library Guide](../../../docs/stdlib.md) for component contracts,
and the [User Guide](../../../docs/user-guide.md) for installation/debug workflows;
do not create a parallel AI-only language specification.

`examples/all_syntax.zhl` is a representative tour, not an exhaustive capability
contract. Historical development/design-freeze prose does not override current
executable behavior. Treat `release/status.json` as checked-in candidate
identity, not proof that a tag or release was published. Additional files or
algorithms in another checkout do not establish support in this distribution.

Read only the reference relevant to the task:

- Exact scalar/aggregate types, representation operations, ready/valid,
  credit, request/response, standard buses, peripherals/RegBus and boundary examples:
  [references/types-and-interfaces.md](references/types-and-interfaces.md).
- Source authoring, state, storage, hierarchy, protocols, numeric rules, and
  production commands: [references/language-and-rtl.md](references/language-and-rtl.md).
- SoC address regions, byte-write RAM, initialized ROM, RV32I and BRS UART:
  [SoC component contracts](../../../docs/stdlib-soc.md) and
  [FPGA demo](../../../examples/soc/README.md).
- `implement`, exact pipelines, egglog, target/resource planning, and formal:
  [references/optimization-and-formal.md](references/optimization-and-formal.md).
- Formal commands, result meanings, and the transfer from typed ZLang through
  Direct-SV bindings into solver harnesses:
  [`docs/formal-verification.md`](../../../docs/formal-verification.md).
- Parser/semantic/IR/backend/tooling changes and regression discipline:
  [references/compiler-development.md](references/compiler-development.md).
- IEEE/bus/crypto/DSP conversion:
  [references/standards-conversion.md](references/standards-conversion.md).

Search for one construct and one close executable witness instead of loading the
entire repository:

```sh
rg -n "FEATURE_OR_TYPE" examples stdlib docs tests zlang
```

## Choose the operating mode

- **Source/design slice:** preserve the stated interface, widths, domains/reset,
  latency/II, backpressure, storage, numeric policy, and oracle. Do not change
  the compiler merely to avoid a valid diagnostic.
- **Compiler defect:** preserve a minimal non-application `.zhl` reproducer,
  confirm documented support, and fix the lowest shared layer. Never add a
  Wi-Fi/FFT/bus/name special case.
- **Capability review:** inspect and report evidence without mutation unless the
  user also requested implementation.
- **Standards conversion:** separate authoritative facts, local architecture
  choices, and unknowns before writing hardware.
Keep one bounded active slice. Do not expand into adjacent features unless the
user explicitly asked to continue until the first blocker.

## Required evidence loop

1. Identify the exact source/top and closest passing witness.
2. Record the expected observable behavior and unsupported boundaries.
3. Make the smallest general change.
4. Run semantic checking immediately.
5. Add or update a focused negative/behavioral/oracle test.
6. Emit direct SystemVerilog and validate it when backend behavior is claimed.
7. Run applicable existing formal routes without broadening their semantics.
8. Run the active task's focused/full gates and diff checks.

Use the repository environment and explicit top:

```sh
.venv/bin/zlang source.zhl --top ExactTop --check --verbose
.venv/bin/zlang source.zhl --top ExactTop \
  --systemverilog build/ExactTop.sv --verilator-lint --verbose
```

The command is `zlang`, not `zlangc`. There is no supported Clash/Haskell output
path. A backend failure or missing tool is never a successful result.

`zlang sim` is the sole simulation command and always uses the Rust native
runtime. Python owns compilation/orchestration and logic-value DTOs, not an
executable fallback. The hidden `--engine native` spelling is migration
compatibility, not a second mode; removed reference/Python/JIT engine names
must fail. Use `--events` for explicit reset and multi-clock schedules,
`--logic-state`/`--strict-uninitialized` for U/X diagnostics,
`--trace`/`--trace-signal` for preferred FST or compatible VCD, and
`--compare-with` for differential RTL
validation.

## Non-negotiable semantic guardrails

- `=` is a current-cycle drive; `<-` is an atomic next-edge state update.
- Types, widths, signedness, fixed scale, reset behavior, latency, II, protocol
  ownership, and clock domains are exact.
- Do not invent `let`, `const`, `var`, `return`, semicolons, runtime procedural
  `if`, implicit casts, protocol adapters, or CDC.
- Compile-time `if` elaborates. Runtime values use `?:`/`mux`/`switch`; runtime
  effects use `when`/`else when`/`else`, `priority`, or `fsm`.
- Integer `%` is compile-time floor modulo, not runtime remainder. Follow
  [the integer-expression contract](../../../docs/compile-time-integers.md)
  for generic arguments, static indices, negative operands and zero divisors.
- `implement { expression intent { ... } }` is the pure-value compiler-selection
  surface. `pipeline(N)` is exact N-cycle hardware. Scalar `pipeline(auto)`,
  `architecture(auto)`, and `explore` are retired. Protocol
  `transform pipeline(auto, ...)` is a separate bounded ready/valid feature.
- Egglog proposes exact pure-value alternatives; it never places registers or
  chooses DSP primitives. Scheduling and resource matching are separate.
- II greater than one is not available to ordinary scalar `implement`. The
  only current temporal-sharing form is the checked ready/valid `a*b + c*d`
  kernel: one shared multiplier, capacity one, latency four, II four, and no
  interleaving. Do not generalize it into HLS scheduling or claim unbounded
  formal proof. Its transaction-stream route may satisfy `required_bmc` only
  after a real `bounded_pass`; `required_proven` remains fail-closed.
- Never move fixed-point quantization, silently resize, guess physical RTL names,
  or weaken fail-closed publication to make a design compile.

## Completion handoff

Report only executed evidence:

```text
Status: DONE | BLOCKED
Slice: exact source/top and observable contract
Changed: files and behavior actually changed
Validation: commands, counts, tools, and exact statuses
First blocker: owning layer and diagnostic
Minimal reproducer: path and command
Not claimed: adjacent features, timing, proof, compliance, or untested routes
```

Never finish with “should compile”, “should synthesize”, “proved”, “meets Fmax”,
or “standards compliant” without the matching executed evidence. If this skill
conflicts with current compiler behavior, follow the repository, record the
drift, and update the skill only after confirming a general rule.

## Simulation I/O

Use [simulation-only source I/O](../../../docs/simulation-io.md) for conditional typed JSONL reads,
pre-edge structured logs and explicit EOF behavior. Activation requires a named
`simulation` block and channel bindings; inactive blocks do not alter hardware.
The runnable `examples/simulation_io.zhl` includes reset, stalls and drain;
VS Code provides **Debug simulation I/O**. Use fresh file outputs or console `-`.

## Project-defined physical mappings

For an external module or memory macro, follow
[the mapping guide](../../../docs/hierarchy-protocols.md) and the
[project lock contract](../../../docs/projects-dependencies.md). Preserve
ports, timing, reset, and collision behavior; pin sources and model identity.
Check the documented bounded shapes and selection mode. Native uses the
ZLang model while RTL comparison executes selected HDL. Never claim a user
macro is proven or a particular foundry qualified solely from its mapping.

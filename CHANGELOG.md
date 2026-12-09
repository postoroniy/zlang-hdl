# Changelog

All notable public changes to ZLang HDL will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and releases use [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
During the alpha series, source syntax, Python APIs, and serialized formats may
change incompatibly when the release notes identify the change. Versioned IR,
artifact, lock, manifest, and verification schemas continue to reject
incompatible input explicitly.

## Unreleased

- Add a single-clock RegBus SoC kit with initialized ROM, byte-write SRAM,
  GPIO, timer and an explicit unmapped-address response.
- Add a source-authored RV32I demo with ROM boot, an SRAM byte-lane test and
  a paced UART register console on BRS-100.
- Preserve initialized ROM sidecars in FPGA bitstream builds. Use the
  revision-specific BRS-100 and OrangeCrab r0.2 electrical constraints and
  synchronized reset release with `--adapt-reset`.
- Shorten selected ZLang examples and stdlib bindings with grouped declarations,
  inline outputs and concise connections.

- Align merged Z3 5.4.2, Playwright 1.65.2 and TextMate 9.4.0 dependencies
  with their audited toolchain pins; preserve strict mismatch checks.
- Verify overlapping Dependabot squash changes against their exact clean
  three-way merge tree while retaining every original signature and DCO check.

- Admit safe unsigned tuple and tagged-union field projections as runtime indices;
  preserve signed and out-of-range rejection (PROJECTED-INDEX-RANGE).

- Preserve exact-width tuple, struct and static vector projections in packed
  expressions through Yosys synthesis (PACKED-AGGREGATE-PROJECTION).

- Fix module-level compile-time `if` without `else`: omit the parser's absent
  branch marker and preserve update, hold and reset behavior (STATIC-IF-NO-ELSE).

- Preserve source reset-contract validation across nested multi-clock emission
  while retaining one root synchronized-release owner (NESTED-MULTICLOCK-RESET).
- Admit safe unsigned vector indices from FIFO fronts, RAM/ROM read data and
  ready/valid payloads; retain signed/too-wide rejection (RESOURCE-INDEX-RANGE).

- Parenthesize nested FIFO logical negation so active-low asynchronous resets
  produce valid Icarus SystemVerilog (FIFO-RESET-NEGATION).
- Preserve high bits in static slices used by packed vector expressions,
  including signed and compound operands (PACKED-STATIC-SLICE).
- Admit safe runtime vector indices from child unsigned outputs using their
  conservative type range; retain rejection of unsafe indices (CHILD-INDEX-RANGE).

- Accept a signed Dependabot squash when its omitted PR paths already match
  the exact mode and object in the landing parent; retain strict rejection of
  unendorsed and altered changes.

- Add bounded project-defined physical mappings for selected ordinary modules
  and a restricted same-clock root 1RW memory, retaining the source model for
  native simulation and exercising selected HDL in RTL comparison. Physical
  equivalence and foundry qualification remain independent obligations.
- Extend modeled clocked external memory mappings for the qualified 1RW, 2RW
  and 1RW+1R configurations with locked HDL sources and declared collisions.
- Bind indexed ready/valid member connections for the supported hierarchy
  profile, with ownership and cycle checks.

- Reject a repeated struct constructor field at its second occurrence, including
  in generic constructors and shorthand initializers (STRUCT-DUP-FIELD).
- Evaluate static vector and tuple selections, struct fields and concatenation
  in the Python verification monitor (MON-AGGREGATE).
- Locate a duplicate import at the repeated declaration in standalone files,
  project builds and lock updates (IMPORT-DUP-LOCATION).
- Fix runtime vector indexing in the Python `VerificationMonitor`. Failed
  assertions report their original source location and sampled cycle (MON-INDEX).

## 0.1.0a24 — 2026-11-22

- Emit RAM and FIFO declarations before the expressions that read them.
  Icarus now accepts a RAM address or FIFO control driven by a later storage
  declaration, and shared reads keep their pre-edge register value (ZL-125).
- Point to the missing policy on `quantize<T>`, the out-of-scope index in a
  range expression, and the reset name when a hardware reset is read as data.
  To include addition in an indexed sum, group its body. For `x=3`,
  `sum(i in 0..2) x + 1` yields 7 and `sum(i in 0..2) { x + 1 }` yields 8 (ZL-126).

- Preserve the full unsigned shift distance in source verification properties. Regenerate verification bundles with IR snapshots v4 or earlier from source before replay. The new snapshot identity forces a fresh result even when using an existing cache (ZL-121).
- Allow narrow, range-proven vector selectors in source verification properties (ZL-122).
- Follow the selected lane of a reshaped or mapped vector when checking RAM address feedback (ZL-123).
- Sample bit slices and representation casts in `VerificationMonitor`, including the source location and cycle of a failed assertion (ZL-124).

- Apply constant bitwise AND masks at the operation width, including narrow masks and signed extension (ZL-117).
- Evaluate vector indices at their declared expression width before addressing elements in Direct SystemVerilog (ZL-118).
- Require priority for overlapping register-equality guards even when their constants have different widths (ZL-119).
- Track zero padding and sign bits separately when checking RAM address feedback through an extension (ZL-120).
- Execute shifts with multi-limb unsigned counts in binary and four-state simulation (SIM-020).
- Emit legal scalar projections and indexed writes for one-bit packed state in Direct SystemVerilog (ZL-115).
- Preserve the unsigned count independently of data width and signedness during shift folding and range analysis (ZL-116).
- Validate pulse spacing across clocked reset and synchronized release (SIM-019).
- Diagnose ambiguous local request/response clock ownership at the declaration (ZL-114).
- Match native scalar CDC outputs to RTL when destination reset is asserted
  between edges. A short synchronous reset masks the output while preserving
  the stored synchronizer state until an active edge (SIM-018).
- Diagnose implicit clock crossings through actual child bindings and selected
  output bits, including registered and synchronous memory outputs. Preserve
  an explicit `sync_level` when it feeds a child in the same module. Direct-SV
  retains ordinary value drivers and all declared CDC ports, and allocates
  synchronizer names around source names. Report unsupported multi-clock
  `delay<N>` and credit-field child bindings at the source (ZL-113).
- Prepare all native protocol input fields before writing any of them (SIM-015).
- Execute lazy simulation events in order, preserving the applied prefix if
  iteration fails (SIM-016).
- Compare tagged-union request and response outputs using their packed ABI
  values (SIM-017).
- Reject AXI burst commands that cross a 4 KiB boundary or exceed the
  address width before issuing AR or AW (BUS-012).
- Validate native event inputs, resets and edges before applying an event
  and retain preceding accepted events (SIM-013).
- Require the declared nominal union type for typed native simulation input
  (SIM-014).
- Diagnose foreign-clock conditions inside nested rule branches (ZL-112).
- Keep only the selected vector element in static hierarchy dependency checks
  and preserve diagnostics for live feedback (ZL-111).
- Track intervening writes across all beats of an AXI4 exclusive read and
  replace older reservations for the same ID (BUS-011).
- Detect local ready/valid feedback through zero-latency RAM and FIFO
  look-ahead controls (ZL-108).
- Keep stored and live bits separate across hierarchy bindings, packed values
  and CSR status readback (ZL-109).
- Report unsupported Direct-SV packet arbitration and VC-credit compositions
  with local storage at the declaration (ZL-110).
- Keep exclusive AXI4 success with the held B response across slot reuse and
  same-edge response replacement (BUS-010).
- Diagnose RAM feedback through scalar protocol members and request/response
  links before lowering (ZL-106).
- Compose nested CSR readback slices through immutable locals (ZL-107).
- Diagnose feedback through nested ready/valid and buffered ready. Preserve
  native backpressure and precise CSR readback dependencies (ZL-105).
- Diagnose combinational feedback through child ready/valid signals and CSR
  projections while preserving registered and independent paths (ZL-104).
- Diagnose combinational loops through FIFO lookahead, RAM bypass and child
  port bindings before lowering (ZL-103).
- Respect narrow exclusive byte lanes and validate RAM witness addresses
  before accepting a write or updating reservations (BUS-009).
- Invalidate overlapping AXI4 reservations when an exclusive write commits
  and preserve unrelated reservations after failed writes (BUS-008).
- Diagnose combinational feedback through named-port RAM controls at the
  source and preserve independent read paths (ZL-102).
- Preserve public port names beside masked named-port RAM helpers (ZL-099).
- Carry the exact signed sum scale through floating-point range
  classification and rounding (ZL-100).
- Retain alignment precision for floating-point sums through their single
  final rounding (ZL-101).
- Keep legacy FIFO declarations and references under the same escaped
  SystemVerilog name (BUS-007).
- Choose a comparison testbench module name distinct from the emitted
  design modules (SIM-012).
- Preserve the carry from adding same-sign floating-point magnitudes
  through final rounding (ZL-096).
- Classify floating-point conversion overflow and underflow using the exact
  source scale (ZL-097).
- Decode wide subnormal significands using an unsigned normalization
  distance (ZL-098).
- Emit typed AXIStream FIFO ports through Direct SystemVerilog with exact
  endpoint accounting and unchanged ready/valid behavior (BUS-003).
- Build generic SECDED parity masks within the existing elaboration budget,
  preserving the extended-Hamming bit layout (ZL-088).
- Reject inconsistent SECDED encoder and decoder dimensions before generating
  the codeword layout (ZL-089).
- Preserve AXIStream ready/valid and sidebands beside synchronous RAM or
  registered ROM (BUS-004).
- Emit multiple globally controlled FIFOs or RAMs with independent state and
  controls (ZL-090).
- Support ready/valid on either side of a globally controlled FIFO (BUS-005).
- Preserve AXIStream handshakes and payload fields beside a CSR bank (BUS-006).
- Emit mixed RAM, ROM and FIFO storage in top and child modules (ZL-091).
- Reject inconsistent layout parameters in halfband, floating-point decoding
  and polyphase interpolation (ZL-092).
- Preserve the leading bit when rounding wide floating-point magnitudes (ZL-093).
- Allocate RAM read-pipeline names without changing the public port names (ZL-094).
- Use the physical CSR access ports for standalone native/RTL comparison (SIM-009).
- Gate FIFO readiness on the effective reset of its own clock domain (SIM-010).
- Allocate the native/RTL testbench instance name alongside its physical signals (SIM-011).
- Preserve the exact exponent through floating-point overflow and underflow classification (ZL-095).

- Keep Z3 5.4.1 and VSCE 4.1.1 coherent with solver extras, release metadata,
  editor manifests, lockfiles and installed build dependencies (CI-001).
- Run signed-commit/DCO and dependency review checks on main pushes, and bind
  the required CodeQL context to completed analysis without changing branch
  protection or bypassing failed, cancelled or skipped checks (CI-001).

- Initialize preserved named-port RAM read results and pipeline stages to zero,
  independently of contents reset, while retaining runtime reset holds (ZL-087).

- Keep saved waveform reload notifications reliable when native file watchers are
  unavailable, with bounded stat observations, duplicate-event suppression and
  complete disposal (VSIX-001).

- Preserve scheduled RAM NO_CHANGE read state and block reset-time WRITE_FIRST bypass (ZL-085).
- Accept rule-backed registered child feedback while retaining true combinational cycle rejection (ZL-086).
- Retain child-signature diagnostics and isolate inferred scalar/array type queries (ZL-084).
- Bound formal engine cleanup, reject uncertain lifetimes and absent proof/cover
  obligations, and invalidate older execution-policy caches (FORMAL-006). Proof
  and cover execution requires Linux CPython with pidfd process support.

- Infer exact child input types through sibling outputs and parent locals,
  preserving input-driven widths, compile-time branch selection and final
  binding/cycle validation (ZL-084).

- Resolve defaulted struct types through their canonical specialization, retaining
  declaration-scoped defaults and rejecting recursive or invalid fields (ZL-082).
- Render exact numeric endpoint comparisons without strict Verilator range
  warnings while preserving four-state RTL behavior; invalidate old proof
  preparations before cache reuse (ZL-083).
- Keep simulation failure diagnostics bounded without expanding retained
  hardware graphs, preserving the original error and selected identity (SIM-008).

- Resolve registered-output initialization and state access through the existing
  compiler-owned native storage names, preserving logical aliases and hierarchy
  isolation (SIM-007).

- Parse dotted field comparisons before angle-specialized calls without confusing
  them with qualified callees (ZL-080).
- Preserve exact connected bounded slices of wide retained state during arithmetic
  proof preparation, keeping existing limits and quantizer boundaries (ZL-081).

- Avoid symbolic state-scheduler exhaustion for disjoint conditional owners,
  preserving exact selection regions and existing compiler limits (ZL-079).

- Preserve exact typed widths and signedness for compound hierarchical inputs
  with stateless Direct-SV temporaries (ZL-078).
- Point import-conflict diagnostics at the declaration in its source file,
  including unsaved editor buffers and UTF-16 positions (LSP-001).
- Align the reviewed Playwright pin with the 1.65.0 editor dependency (CI-001).

- Preserve per-iteration immutable locals in structural generation and reject
  duplicate immutable declarations instead of silently retaining the first (ZL-074).
- Resolve read-only child protocol inputs and derived `transfer` before aliases
  and guards, sharing the exact typed driver and any declared delay (ZL-075).
- Allow globally controlled RAM alongside user registers/rules without losing
  controller state, write independence, collision policy or read latency (ZL-076).
- Hold the complete native RAM read pipeline during reset when `read_data` is
  preserved; retain existing U/X behavior and native ABI v13 (ZL-077).

- Keep full-history secret detection strict while recognizing the exact reviewed
  compiler-source digest in the FPGA qualification inventory (CI-002).

- Retain stalled bus request/slot payloads and canonical CSR responses, issue
  CSR accesses once, and preserve APB/AHB and fixture CSR byte-write contracts.

- Preserve FIXED/INCR/WRAP burst encodings and complete AW payloads in
  `AXI4WriteManager`; inactive request slots now contribute zero to its
  one-hot OR selector. Handshake timing and the USER profile are unchanged.

- Unify Gowin/Lattice DSP and memory imports under vendor namespaces, retaining
  the old import paths and short architecture names. Canonical fully qualified
  architecture identities change; regenerate identity-bound products.
- Add bounded scalar DSP and 256×16 synchronous RAM bindings for iCE40
  UltraPlus, Lattice Nexus, Gowin GW2A and Arora V, plus a shared-pool Gowin
  9×9 multiplier mode. Preserve the existing GW1NR9/Lattice ECP5 profiles and
  Direct-SV/native ABI contracts. New targets do not imply new board flows.

- Clarify Gowin/Lattice support contracts and consolidate qualification records;
  correct the manual font-license bookmark to its own final-page heading.

- Add source-defined Gowin GW1NR9 and Lattice ECP5-25F/85F targets, explicit
  BRS/EPM11 and OrangeCrab revision profiles, and bounded OSS synthesis,
  routing and bitstream flows over the existing Direct-SV backend. Export
  Gowin EDA batch projects separately; the executable OSS flow and the vendor
  project export have distinct contracts. Direct-SV and native ABI v13 are retained.
- Add bounded Gowin/Lattice DSP + fabric and preserved-content BRAM/FIFO profiles,
  exact whole-macro reservations, actual-RTL model/replay checks and explicit
  board qualification fixtures. Unsupported native FIR/input-register and
  dedicated cascade modes remain fail-closed.
- Fix synchronous legacy RAM `no_change` collision handling and bounded-tool
  cleanup of identified cross-session descendants. Proof-only arithmetic
  preparation retains arithmetic-to-predicate boundaries and avoids redundant
  literal-true SMT queries with a fresh policy identity and unchanged limits.
- Fix lossless carrier sizing in the independent fixed-conversion formal
  reference, including left rescaling, signed minima, rounding and saturation.
  Previous reference preparations are invalidated; native and generic
  production conversion semantics are unchanged.

Alpha update consolidating native simulation ownership in the audited Rust
runtime, extending nominal enum backing/value declarations, and publishing a
complete reproducible simulation workflow. Native runtime ABI v13 replaces the
previous runtime contract;
the SimulationPlan hardware schema and Direct-SystemVerilog semantics remain
unchanged.

### Added

- Add basic GPIO/timer/PWM/capture/UART/SPI/I²C cores with fixed widths and
  compile-time timing parameters and small CSR-backed RegBus32 wrappers for all
  seven families. No IRQ/DMA, vendor register compatibility or software drivers.

- Simulation-only typed JSONL channels with explicit activation/EOF, pre-edge
  logging, native/Direct-SV differential execution and plan-bound debugger
  recipes. Inactive directives preserve the synthesized DUT and native ABI v13.

- Add a simple `make install` runtime setup, runtime/development/release Python
  bootstrap profiles, and a separate pinned `formal` extra. `make venv` keeps
  the full release setup as its default.
  Profiles preserve existing packages and all test/security/release gates.

- Passive typed `Tee`/`RvTee` stream taps with explicit debug outputs and
  external-wrapper examples for Vivado ILA and Quartus Signal Tap. No storage,
  flow control, CDC or vendor IP implementation is added by a tap.

- Optional exact SDK locking through project schema 2 and lock schema 3, including
  compiler/runtime and bundled stdlib inventories with fail-closed cache reuse.
  Legacy project and lock schemas remain supported.
- Shared binary32/binary64 floating-point stdlib components under `std.math.fp`,
  with explicit operations, rounding modes, flags and buffered transaction flow.

- Three manifest-driven manuals: Language Reference, Standard Library Guide
  and User Guide. Canonical Markdown chapters also build the PDFs; schema-3
  documentation metadata, portable inter-book navigation and whole-set release
  checks replace independently maintained condensed reference chapters.

- Extended-Hamming SECDED for payload widths 1…64, with pure encode/decode
  functions and one-stage ready/valid wrappers. Result validity distinguishes
  corrected data from detected uncorrectable words.
- Exact Farrow fractional-delay filters with M=0…3, K=1…8, accepted-sample
  history and an M+1-edge globally stalled pipeline. Linear/cubic Lagrange
  profiles use explicit binary coefficients; output rounding is final-only.
- Polynomial-basis GF(256) arithmetic and full-frame systematic DVB
  RS(204,188) encoding with explicit status-before-payload framing.
- Errors-only DVB RS(204,188) decoding with explicit iterative BM/Chien/
  Forney phases, checked shortening positions and post-correction syndromes.
  Status precedes payload; detected failures never emit trusted data.
- Framed K=7 Viterbi with one hard/3-bit-soft ACS engine, RAM survivor
  history, full traceback and deterministic path ties. Explicit word markers
  preserve the current encoder's G0/G1 transmission order without tail bits.

- Normalized CORDIC vectoring/atan2/magnitude, atomic two-bank coefficient
  reload and explicit one-MAC folded FIR. Separate exact and final-quantized
  FIR variants preserve their numerical and accepted-sample contracts.
- Polyphase FIR and CIC interpolation, linearly interpolated ROM NCO, and
  symmetric halfband ×2 decimation/interpolation with checked coefficients.
  Each component has explicit latency, backpressure and numerical boundaries.

- Rotation-only `RvCordicSinCos` for signed P=8/12/16 binary-turn angles and
  `fixed<16,14>` outputs, with explicit iteration/accuracy bounds, N+2-edge
  globally stalled pipeline and runnable stimulus.

- Accepted-sample NCO/ROM sine-cosine, explicit-width modular CIC decimation,
  exact polyphase FIR decimation and reusable 24-bit scrambler/K=7 encoding.
  The 802.11a project now imports the same pure coding kernels.

- Buffered `RvFork2`/`RvJoin2`, framed byte-stream CRC-32, and immutable-
  coefficient parallel fixed-point FIR with exact or final nearest-even/
  saturating output. Standalone examples include JSONL stimulus.

- Compile-time integer `%` supports generic value arguments, static indices
  and compile-time `if`, including negative operands with floor-modulo
  semantics. Zero divisors report source diagnostics; runtime remainder
  remains unsupported.

- Nominal enums may use exact `bit`, `bits<W>`, or unsigned
  `uN`/`u<W>`/`uint<W>`
  backing types and may mix implicit and explicit member codes. Implicit values
  start at zero or
  continue from the preceding resolved code. `enum_encode` returns the exact
  backing type, providing an explicit arithmetic boundary for unsigned-backed
  enums while direct arithmetic on nominal enum values remains rejected.
- Compiler-owned native debug bundles, event-level DAP contracts, and bounded
  waveform range contracts provide the source/identity boundary for the
  Linux-x64 debugger and waveform preview. They do not alter production plan,
  RTL, semantic, or implementation identity, and the universal VSIX remains
  editor/LSP-only.
- The Linux-x64 waveform editor reads VCD and FST through one bounded native
  query service. It provides lazy signal loading, hierarchy/filtering, drag
  ordering, nested groups, exact/pattern/edge value search, up to four
  viewports, persistent layouts, and an opt-in loopback-only Waveform Control
  Protocol v0 endpoint. GHW is intentionally unsupported.

### Changed

- Rust is now the sole executable owner of both two-state and per-bit
  `0`/`1`/`U`/`X` simulation. Python retains compilation, orchestration and
  immutable logic-value DTOs but no shadow state machine or fallback evaluator.
  ABI mismatch and a missing native wheel continue to fail explicitly.
- Native-simulation guidance now covers combinational inputs, single-clock
  cycles, explicit reset and multi-clock JSONL events, bounded repeats,
  four-state initialization, preferred compact FST or compatible VCD output,
  differential Icarus/Verilator
  replay, artifact retention, and failure semantics.

### Fixed

- Wait for the matching native debug session and initial entry stop in the
  typed waveform host gate. Failed DAP responses retain command details for
  diagnosis.

- Escape the complete pinned SystemVerilog keyword set in generated identifiers,
  preserving logical names and rejecting physical-name collisions (ZL-068).

- Preserve compiler-owned error locations across parser callback validation,
  semantic declarations, storage controls, CSR, rules/priorities, hierarchy,
  callables and timing checks. LSP follows unsaved CRLF/UTF-16 edits and
  attributes imported failures to their definition files.

- Mixed module-level and rule register updates point to the conflicting action
  in CLI and LSP diagnostics, including indexed writes and unsaved edits.
- Direct-SV emits direct conditional branches for an isolated resettable register,
  omitting redundant hold assignments while preserving exact arithmetic, reset
  and unknown-control behavior.

- Bind manual source links to the matching public release tag and candidate file
  hashes, reject altered PDF source URLs, and rebuild the three-book set from
  corrected documentation (DOC-001). Clarify final-a24 maintenance policy while
  retaining private vulnerability reporting and existing licence grants.

- Correct indexed writes to packed vector output registers without changing their
  public ABI; revalidate loaded verification-bundle inputs before cache reuse,
  including bundles without diagnostic maps; treat invalid UTF-8 cache entries
  as misses. Reject ignored FIFO/ROM target segments, preserve concise typed
  callable actuals and compact `<=` constraints, and resolve same-file names in
  inactive generic modules without accepting unbound hardware.

- Pin the patched minimatch 11.0.1 across editor packaging and LSP dependencies
  (GHSA-g3hv-75wg-m249). A source-hash-verified client compatibility patch keeps
  file watching and file-operation filters working with the new matcher API;
  npm audit still requires zero findings across the complete lockfile (CI-001).

- Keep dependency upgrades coherent with release checks: Z3 matches the
  solver package pin, and VSCE is checked against the shared editor
  toolchain, package manifest, lockfile and installed build dependency (CI-001).
  Formal subprocesses retain the selected Z3 across OSS CAD Suite launchers;
  result caches now bind executable identities and reject earlier unbound
  entries without changing DUT semantics or solver limits.
  GitHub PR integration checkouts validate both complete source histories and
  the exact merge tree; ordinary publication still rejects unreviewed merges.

- Hosted EDA and release regression concurrency matches the qualified four-worker
  full CI lane; LSP deadlines and test coverage remain unchanged. EDA JUnit
  reports are retained even when the regression fails (CI-004).

- Hosted ancestry-gated CI lanes fetch complete Git history. Community history
  validation rejects shallow repositories even when the public baseline is
  visible, preserving detection of older denied ancestors.

- Every supplied runnable JSONL example has a named debug launch. The live
  waveform can switch examples with automatic session termination and correct
  top/stimulus selection, including multi-root workspace paths.

- Typed signed/ready-valid JSONL now launches in the native debugger. The
  checked-in CORDIC launch and live waveform session switching replace stale
  RuleAction rows and identify the active module in the live tab.

- Retain nominal enum and aggregate type facts in generic module
  specialization (ZL-070); compare tagged-union wire outputs through the
  native packed wire/protocol ABI instead of invalid DTO repacking (SIM-006).

- Patch locked VSIX build dependencies for MSAL and qs security advisories, and
  keep language-client and setuptools upgrades aligned with their toolchain pins.

- Invalid callable bodies and empty vector literals report source-positioned
  diagnostics instead of Python tracebacks, including `--check` and LSP edits
  (ZL-069). Empty vectors remain unsupported; valid callable semantics are unchanged.
- Go to Definition resolves declaration names and type/constructor/direct-call
  references in deferred generic function and operator bodies. Lookup preserves
  lexical shadowing and exact imported origins; stale symbol shards are invalidated.
- Failed incremental SDK validation cannot retain cached typed products or
  replace a project lock with an incompatible compiler/runtime/stdlib inventory.
- Compile-time packed slices preserve arithmetic grouping and lexical generate
  indices. Packed-vector offset scaling preserves a conditional index's exact
  width, and native/RTL comparison gathers strided aggregate ABI fields.
- Native plan lowering keeps capture-dependent memoization local to each pure
  function invocation, including repeated and nested calls.
- Formal deadlines terminate owned descendant processes as well as their
  wrappers, without changing solver limits or proof-status requirements.
- Standalone navigation isolates imported source spans; indexed standard-library
  resolution avoids repeated dependency-closure parsing and reuses retained
  source paths. SystemVerilog physical bindings escape the `config` keyword.
- Secret scanning distinguishes the two documentation source SHA-256 fields
  in release metadata from API credentials. The exception is restricted to the
  exact file and whole hash fields; default rules and full-history scanning
  remain enabled. Redacted findings now include locations for diagnosis.
  The synthesis cache-hash exception no longer bypasses scanning its whole file.
- Manual PDF layout keeps sentence punctuation attached to inline code and
  preserves CLI prefixes and multi-character operators. Release checks reject
  detached punctuation and split tokens. Language examples now use a meaningful
  arithmetic assertion and exhaustive union match; indexing and AXI4 limitations
  agree with their documented bounded support.
- Native simulation documentation consistently uses reset assertion booleans,
  including active-low pins, and distinguishes declared initial values from
  uninitialized U startup.

- Compile-time conditions evaluate the existing integer `&`, `|` and `^`
  operators. Composite callable input types resolve earlier explicit generic
  arguments and derived defaults without capturing caller parameters.
- Callable loop indices and index refinements have declaration-local scope;
  a caller's `generate` binder cannot be captured or shadow a callee binder.
- Optional guard-range inference retains opaque calls when its expansion
  budget is exhausted, without inventing index bounds or relaxing mandatory
  validation. Canonical expression lowering handles deep DAGs without relying
  on the Python recursion limit.
- Direct-SV function materialization deduplicates copied pure regions and
  evaluates closed complex captures once before their loops. Packed reduction
  elements retain their explicit result widths across RTL frontends.
- Packed singleton bit-vector projections use the scalar RTL value rather
  than an illegal bit select on a scalar declaration.
- Packed struct fields retain their exact typed widths, including conditional
  narrowing, so supported RTL frontends cannot shift adjacent field mappings.
- The SystemVerilog reserved-name policy escapes `release` on physical ports
  and instance bindings, retaining source names and collision rejection.
- Native/RTL comparisons resolve relative artifact directories before tool
  execution, retaining nonempty-directory and symlink rejection.
- Native/RTL comparison playback uses hashed data stimuli instead of
  replicating executable testbench code for every sample in a long trace.

- Generic module headers close their syntax-highlighting parameter scope
  before inline or multiline `where` constraints, including adjacent comments
  and nested coefficient types. The scope no longer spills into the body.
- Direct-SV signed-to-unsigned saturation clamps negative values before
  casting away their sign. Unsigned sources avoid a redundant lower clamp.
- Storage controls resolve immutable locals before validation and retain
  them in selected RTL/native plans. Resettable native register writes retain
  their source write controls.
- Typed integer/bit constants are available to specialization constraints;
  constant predicates and derived callable defaults use the existing exact
  compile-time semantics without capturing caller parameters.
- RTL proof preparation keeps arithmetic naming stable and removes only
  unreachable library declarations. Changed preparation policies invalidate
  incompatible formal evidence; connected opaque cells remain unsupported.

- Opening an unspecialized module with a default derived from a required
  earlier parameter no longer shows a false LSP error. Concrete compilation
  still requires specialization; undeclared and invalid defaults remain errors.

- Go to Definition resolves imported stdlib declarations for standalone files,
  while retaining exact compilation-closure checks. Project locks are not a
  prerequisite for navigating compiler-shipped modules.

- LSP accepts empty/EOF spans, routes closed-import diagnostics to their exact
  source snapshots, and clears retired markers without crashing the worker.
  Manifest/lock lifecycle changes trigger read-only rechecks of open documents.
  Editor metadata observation no longer depends on the recursive workspace
  watcher: lock deletion, recreation and atomic replacement also recheck when
  that feed is not ready or excluded. Failed VSIX host checks retain watcher,
  LSP and diagnostic logs in CI.
- RTL equivalence preparation flattens the actual bound hierarchy before
  width reduction, avoiding oversized DSP solver operands without narrowing
  the primitive model or relaxing proof depth, deadlines or reset contracts.
  Preparation and execution caches reject incompatible lowering recipes.
- Semantic declaration errors retain the offending type, port, register or
  storage location in editor diagnostics, including imported type definitions
  and unsaved line shifts. Inherited clock/reset contracts remain unchanged.
- Native/RTL differential tests bound Verilator/C++ compilation separately
  from simulation execution. Timed-out tools retain phase-labelled logs and
  partial output instead of discarding the build diagnostics.
- CI dependency checks bind the Python Z3 pin to the reviewed solver version
  and the Playwright manifest/lock to the editor toolchain. CodeQL steps use
  one pinned revision and update together. Preparation-failure unit tests no
  longer depend on EDA tools being installed.
- Frozen formal evidence reconstructs the typed miter before accepting retained
  source or cached results. Changed assertions, harnesses, bindings, top modules
  and obsolete DSP models fail validation instead of reusing earlier evidence.
- The DSP48E1 verification model uses physical operand and accumulator bits;
  descriptive width parameters cannot conceal malformed sign extension.
- Formal proof and cover runs accept relative, nested and spaced work paths
  without depending on the caller's working directory.
- Source breakpoints inside rule/FSM action bodies bind to their typed action
  range and highlight the requested line when hit. The stopped source position
  stays fixed while inspecting values or editing breakpoints and clears when
  execution resumes.
- Live debugger waveforms include clock/reset controls with the declared edge
  and polarity. Reset-only and coincident-clock events, restart, and saved
  VCD/FST export retain the same event-tick transitions.
  Ending a debug session stops live polling and drains queued DAP requests
  before the client closes its transport.
- Closing a saved waveform stops new native queries immediately, flushes one
  shutdown request and EOF, and tolerates repeated disposal. Final replies are
  drained before reporting process exit; transport failures remain visible.
- Live waveform additions count hidden rows and channel copies against session
  limits, keeping saved layouts reloadable. Disconnected WCP clients no longer
  leave socket errors unhandled.
- Waveform pan/zoom preserves unchanged signal rows and updates values in place.
  Saved-trace rendering visits only viewport changes plus the preceding state,
  preserving U/X masks and short pulses without rescanning the full trace.
- The Linux-x64 VS Code extension registers `.zhl` source breakpoints, enabling
  gutter clicks and F9 without `debug.allowBreakpointsEverywhere`. Continue
  stops after the selected rule, FSM transition or verification event.
- Live waveform layouts now autosave and survive panel reopening and debugger
  restart, including groups, styles, bookmarks and split views. Saved and live
  views share session controls; live layouts use explicit templates and offer
  read-only Refresh, signal selection and FST/VCD export.
- Native simulation aligns short tagged-union payloads with the packed ABI,
  matching SystemVerilog and field projection. Debugger values can be added to
  the live waveform with compiler-owned enum, aggregate and interface metadata.

- Waveforms refresh during time panning, use the selected signal for change
  navigation, and preserve missing signals as removable faded holders on reload.
  Rows support independent presentation and Cut/Copy/Paste. Live debugger and
  saved waveform workspaces keep their state while switching editors.
- `make venv` refreshes the local VS Code extension when available;
  `make editor-install` rebuilds and installs the current checkout explicitly.
- Native editor packaging rejects private source paths in diagnostic metadata;
  reviewed executables use anonymous, reproducible source-location labels.

- The reviewed Linux native wheel now exports the Rust-owned FST writer used by
  `zlang sim --trace FILE.fst`; release auditing accepts only the two exact
  Apache-2.0 workspace components embedded with local Cargo package URLs,
  scans the embedded CycloneDX document as an SBOM, and the full CLI regression
  verifies that the distributed wheel writes FST.
- Project, imported-source, `zlang sim`, and lock-update failures now retain the
  actual source file and exact span across cached and transitive compilation;
  syntax and semantic errors are reported without a Python traceback or a
  misleading top-level-file location.
- CLI preflight validates formal bounds and output/work-directory separation
  before compilation, cleans implicit verification work after failure, and
  publishes RTL and reports atomically. Missing Verilator and publication I/O
  failures now remain concise diagnostics and never leave a final partial
  artifact.
- Explicitly backed enum declarations keep contextual words such as
  `reserved`, `reset`, and `priority` scoped as enum members in VS Code and do
  not produce LSP diagnostics.
- Struct fields, enum members, tagged-union variants and fields, protocols,
  interfaces, resources, modules, and their nested symbols publish exact,
  non-overlapping parser-owned ranges. Long mixed declaration files therefore
  remain stable in VS Code Outline and Sticky Scroll.

## 0.1.0a23 — 2026-10-13

Corrective alpha restoring the reviewed dependency floors lost during the a21
history-isolated projection and fixing native verification reads of
output-owned register state. Native simulation ABI v12 and language semantics
remain unchanged.

### Fixed

- Restored the current `egglog==14.0.0` production engine and
  `vscode-languageclient==10.1.2` editor closure, and advanced the pinned
  CodeQL action to 4.38.3. Release review and preflight now compare external
  dependency, workflow-action, build-tool, and EDA pins against the previous
  public tag and reject any silent downgrade.
- Native simulation verification overlays now bind `out reg` reads to the same
  collision-free runtime storage slots as the hardware expression graph. This
  fixes complete stateful designs whose assertions or covers read registered
  outputs, including the QRISC PC/flags conversion witness.
- Reusable source-authored RegBus, AHB-Lite, AXI4/AXI4-Lite, AXI burst,
  AXI-Stream, APB, and Wishbone cores now specialize to the enclosing module's
  one exact clock/reset contract instead of imposing a fixed reset policy.
  Physical pin/application tops remain explicit domain owners; synchronous
  active-high and asynchronous active-low systems reuse the same protocol
  implementation, while absent, ambiguous, or mismatched state ownership
  remains fail-closed.
- Project diagnostics now retain the exact indexed source path and span.
  `zlang lock update` reports source syntax errors without exposing a Python
  parser traceback, and `zlang SOURCE --check` no longer attributes an error in
  an imported or sibling module to the requested top-level file.

## 0.1.0a22 — 2026-10-11

Community alpha publishing the a21 feature set after the signed a21 candidate's
release workflow failed before artifact publication. It adds explicit
output-state ownership, bounded exact implementation exploration, target-aware
Fmax ranking, a narrow formally
checked capacity-one sharing route, and opt-in per-bit native logic-state
simulation. These facilities remain bounded by the documented alpha support
matrix and do not introduce general HLS, unbounded temporal proof, or full
electrical X/Z simulation.

### Added

- Native simulation JSONL schedules accept a bounded positive `repeat` count
  per event, allowing long idle, stall and backpressure intervals without a
  project-specific generator. Repeated events retain one parsed record and are
  consumed lazily instead of allocating one copied mapping per logical event.
- Native simulation has an opt-in per-bit `0`/`1`/`U`/`X` logic-state mode.
  Uninitialized register bits begin as `U`, accepted writes turn unresolved
  `U` into computed `X`, controlling values resolve uncertainty where exact,
  and strict observation reports `U` and `X` distinctly. Initial-register
  overrides, logic-valued input events, selective VCD traces, and the companion
  `__zlang_meta/*_u_mask` signals preserve the otherwise unrepresentable `U`
  provenance. Initial overrides use compiler-owned hierarchical state paths;
  failed edges roll back logic and trace state atomically, and storage-plane
  synchronization writes only changed registers or memory cells. The ordinary
  two-state path remains unchanged; `Z` and
  electrical resolution are not modeled. The native plan/runtime contract
  advances to ABI v12.
- Formal bundle replay has an explicit immutable `smtbmc` execution-route
  identity and an opt-in deterministic solver matrix. Hosted nightly evidence
  requires separate Z3, Boolector and Bitwuzla executions and records Yices and
  cvc5 as corroborating executions over the same immutable bundle and compiler
  lowering; solver agreement never promotes bounded evidence to an unbounded
  proof or detects every shared front-end/lowering defect.
- Eligible `implement` sites perform bounded, deterministic exact-value
  exploration and retain structurally distinct alternatives for the existing
  candidate providers. Count-based hard ceilings and session-owned,
  certificate-rechecked caching bound the work without caching target, intent,
  or formal outcomes.
- The capacity-one ready/valid `a*b+c*d` implementation has an executable
  transaction-stream BMC route. `available` retains honest advisory evidence,
  `required_bmc` requires an actual `bounded_pass`, and `required_proven`
  remains fail-closed because no unbounded proof is claimed. Machine-readable
  evidence now publishes the exact bounded relation, depth, solver/tool
  context, reset contract when represented, latency, II, capacity and
  same-edge retire/reload facts; solver matrices distinguish a shared immutable
  problem from per-solver runs and report disagreements explicitly.
- A vendor-neutral AI guide, an updated Qwen project skill, and a dedicated
  formal-verification guide describe exact types/interfaces, evidence status,
  and the typed-IR-to-Direct-SV binding and solver flow.
- `out reg name : T [@clock] [= reset]` declares output-visible state. It
  follows ordinary register hold, clock-domain and optional-reset semantics;
  protocol endpoints remain explicit protocol ports rather than registered
  scalar outputs.
- `drive name = expression` is the explicit transient scalar-output action in
  rule, priority and FSM action blocks. An undriven cycle produces zero.
- Bounded structural generation accepts nested `generate` blocks and
  compile-time `if` branches while retaining the existing total expansion
  limit.
- CSR `on_read`/`on_write` events may select explicit `post_accept` timing.
  The selected write-data or read-hit event is captured at the accepting edge
  and published for the following cycle; existing events retain their
  `active_transfer` default. CSR JSON and Markdown maps record the phase.

### Changed

- Public examples now have one indexed ownership catalog. The IEEE 802.11a
  project keeps the independently reusable scrambler and convolutional encoder
  as separate IEEE-stage owners while IFFT reorder/cyclic-prefix logic remains
  with its shared transform transaction owner. It uses manifest/lock-driven
  native simulation and formal commands and retains generated artifacts and
  reduced reproducers under explicitly documented regression ownership.
- `zlang sim` is documented as the single native simulation command and no
  longer advertises a redundant engine selector. The previously accepted
  `--engine native` spelling remains a hidden migration no-op for this alpha;
  removed `reference`, `python`, and `jit` selectors still fail explicitly.
- `maximize fmax` reaches target planning unchanged. Under
  `measured_preferred`, exact routed evidence ranks before synthesis evidence
  and structural estimates; `measured_required` remains fail-closed when no
  matching measured evidence exists. This is evidence-ranked candidate
  selection, not an achieved device/silicon frequency guarantee.
- Verification run reports advance to schema v9 and the result cache to v4 so
  the exact formal execution route participates in run and cache identities;
  older records fail closed rather than guessing a route.
- `<-` now denotes state update only. Applying it to an ordinary `out` wire is
  a source error that points at the exact target and explains the explicit
  `out reg` and `drive` alternatives; no unsafe automatic quick fix is offered.
- Compiler-private FSM rule signals use readable transition-derived names.
  Semantic rule identities and public ports remain unchanged; the RTL naming
  schema advances to v5.

### Fixed

- Installed wheel/sdist validation now checks `zlang`, `zlang-lock`, and
  `zlang-verify` through one canonical CLI identity contract. This prevents
  hosted release YAML from drifting from the supported `zlang lock` and
  `zlang verify` display names.
- Release validation derives the final PDF page geometry and sole cover-raster
  dimensions from the artifact itself and rejects stale decorative metadata,
  including the previously observed portrait-cover substitution. The release
  test floor now counts only deterministic JUnit evidence; separately required
  performance evidence cannot conceal lost deterministic coverage.
- Native vulnerability auditing distinguishes OSV Scanner's documented
  findings exit from infrastructure failure, parses complete reports before
  applying exact reviewed exceptions, and rejects inconsistent exit/report
  combinations, incomplete coverage, and stale exceptions.
- The locked VS Code build inventory updates transitive `brace-expansion` to
  5.0.12, closing the current nested-brace denial-of-service advisories before
  VSIX packaging.
- Child specialization identity no longer depends on physical parent context
  or aggregate-output consumption, so repeated aggregate children and sibling
  FSM modules retain one declaration/binding/content-owned specialization.
- Public aggregate ABI finalization rejects ambiguous flattened leaves such as
  `queue.head.valid` and `queue.head_valid`, reporting both logical paths and
  source spans instead of silently choosing one.

## 0.1.0a21 — 2026-10-11

Signed alpha candidate whose hosted publication workflow failed before a
GitHub Release was created. No a21 package or release artifact was published;
the complete reviewed feature set and release notes are carried forward into
0.1.0a22 together with the release-contract fix.

## 0.1.0a20 — 2026-10-07

Community alpha carrying bounded runtime packed selection, target-neutral
implementation-provider foundations, and a deliberately narrow ready/valid
temporal-sharing implementation. Existing scalar `implement` behavior,
arithmetic semantics, Direct-SystemVerilog ABI, and native simulation ABI v11
remain unchanged outside the documented new candidate forms.

### Added

- Runtime packed-bit indexing and fixed-width packed slices are accepted only
  after compiler range proof. Native simulation and Direct SystemVerilog use
  the same LSB-zero selection semantics and reject unproven accesses.
- `implement` now evaluates a bounded, target-neutral II=1 CSA multiplier
  alternative for exact uniform integer products up to 16 bits per operand.
  The existing generic product remains available and the candidate is checked
  through the normal semantic-reference formal path.
- The target candidate-provider boundary now has a `multiply` family. The
  source-described Series-7 `Xilinx7Multiply` templates can select an exact
  DSP48E1 full-width product when the existing explicit physical binding and
  legal latency configuration are present; unsupported shapes fail closed to
  generic logic.
- One explicitly flow-controlled ready/valid transform may select the exact
  integer kernel `a*b + c*d` with one shared multiplier. It is
  non-interleaved, has capacity one, latency four and II four, and supports
  same-edge output retirement plus next-input admission. Scalar/fixed-rate
  `implement` remains II=1 only; required-formal candidate selection stays
  fail-closed for this bounded BMC-only temporal relation.

### Changed

- Direct-SystemVerilog-only CLI emission demands only its required compilation
  products. Formal, report and document products remain demand-driven.
- Candidate providers, target capabilities, memory capability assessment, and
  temporal scheduling/resource-binding records now have target-neutral,
  compiler-owned boundaries. They do not introduce a general HLS scheduler.
- Development and CI commands use the checkout-local `.venv` and a unique
  `build/tmp` scratch directory; they reject sibling/ambient virtual
  environments rather than silently importing another checkout.

### Fixed

- Direct-SystemVerilog constant normalization preserves typed widths,
  signedness, origins and expression DAG sharing while folding exact constant
  subexpressions before rendering. This bounds redundant generated expression
  work without changing emitted hardware semantics.

## 0.1.0a19 — 2026-09-29

Community alpha carrying two compiler-owned CSR interoperability fixes and a
safer pre-tag release-candidate path. Language timing, numerical semantics,
generated RTL behavior outside the corrected CSR cases, and formal policy are
unchanged.

### Added

- Reusable CSR groups may contain native `split<32>` 64-bit values. Group
  expansion, child hierarchy projection, simulation and Direct SystemVerilog
  retain one authoritative typed logical value.
- The release workflow can run the exact release validation and EDA gates
  manually on a prospective tag without publishing. Tag-triggered publication
  remains conditional on the signed tag matching protected `main` exactly.
- A versioned release regression ledger binds every accepted fix to permanent
  source paths and focused tests. Release preflight now fails closed when a
  recorded fix, source, test selector, baseline tag or disposition is missing.

### Fixed

- CSR `ro` and sticky-W1C bindings can consume exact members of typed aggregate
  input ports. The compiler retains the member expression and rejects missing
  fields, type mismatches, command-member targets and implicit clock-domain
  crossings.

### Compatibility

- The separate native runtime wheel is version `0.1.0a19`; the serialized plan
  and runtime contract remain ABI v11.

## 0.1.0a18 — 2026-09-29

Corrective alpha carrying the accepted `0.1.0a17` compiler, native simulator,
editor and documentation content after its release EDA gate selected the wrong
Z3 executable. Language, compiler, generated RTL and verification semantics are
unchanged.

### Fixed

- The release EDA job now prepends the pinned Python scripts directory before
  checking the tool inventory, so Z3 4.13.4 is selected even when the OSS CAD
  Suite also provides Z3 4.15.5.

### Compatibility

- The separate native simulator wheel is version `0.1.0a18`. Its plan/runtime
  contract remains ABI v11 and is otherwise byte-equivalent in implementation
  to the reviewed `0.1.0a17` runtime source.

## 0.1.0a17 — 2026-09-28

This alpha carries the reviewed native simulator source and accepted compiler
fixes forward under a new version. Its plan/runtime contract is ABI v11; it
does not reuse the published a16 tag.

### Added

- Nightly Z3-backed standard-library contracts and a source- and JUnit-bound
  coverage inventory distinguish proven properties, bounded checks, partial
  coverage, and unverified declarations. These checks do not claim complete
  AXI4 or FIFO verification.
- `zlang sim --compare-with iverilog|verilator` emits the normal direct
  SystemVerilog implementation, drives the same event schedule, and compares
  every physical output after every event with the native simulator.

### Fixed

- The 802.11a eager-result regression now compares physical input content
  without depending on checkout path ordering or duplicate installed stdlib
  copies. Compiler semantics and generated RTL are unchanged.
- Community example inventory no longer silently excludes an 802.11ad
  experiment; the public source tree is explicitly checked to omit it.
- Formal release checks use Z3 4.13.4 consistently with the executable
  standard-library contract tests.

### Validated

- The native simulator and compiler complete bounded checks of the large
  structural receive-shim source used in private regression review; the source
  and its tests are not part of the Community release projection.

### Compatibility

- The separate native runtime wheel is version `0.1.0a17`. Its serialized plan
  and runtime ABI advance to version 11; mixing older compiler/runtime packages
  fails closed.
- Native is the only simulation engine. The retired `reference`, `python`, and
  `jit` selectors produce a migration diagnostic; independently generated RTL
  can be checked with either Icarus Verilog or Verilator.

## 0.1.0a16 — 2026-09-25

Community alpha focused on bounded compilation and simulation of large
structural designs, plus LSP resilience. Language, fixed-point, RTL and formal
semantics are unchanged.

### Fixed

- Shared typed expression subgraphs remain shared when pure functions are
  instantiated, preventing exponential compiler and editor memory growth.
- LSP requests have bounded supervision so an unexpectedly expensive analysis
  cannot leave the editor waiting indefinitely; ordinary diagnostics and
  navigation retain compiler-owned semantics.
- Reference and native simulators now lower nested pure functional regions
  into bounded primitive-plan regions without duplicating their bodies. A large
  structural stress case now runs with exact reference/native/typed cycle
  parity rather than exhausting the plan budget.

### Compatibility

- The serialized native simulation plan and runtime ABI advance to version 10.
  The Python compiler and separate Linux x86-64/WSL2 native wheel must both be
  version `0.1.0a16`; mismatched older wheels fail closed. The independent
  reference simulation engine remains available.

## 0.1.0a15 — 2026-09-24

Corrective Community alpha carrying the accepted `0.1.0a14` compiler tree after
its unpublished release workflow exposed an over-broad persistent-cache test.
It retains that candidate's native simulator, LSP live editing, AXI4 stdlib and
release-hardening changes without altering compiler or hardware semantics.

### Fixed

- The LSP persistent-symbol-cache regression now inspects only its owned
  `symbol-v1` namespace instead of also counting incremental workspace parse
  cache shards beneath the shared XDG cache root. Product behavior is unchanged.

## 0.1.0a14 — 2026-09-23

Community alpha consolidating accepted compiler, simulation, LSP live editing and
standard-library work since `v0.1.0a13`. The native simulator remains a separate
audited Linux x86-64/WSL2 binary; its Rust/Cranelift sources and all private
development collateral are excluded from the Community source tree.

### Changed

- Full AXI4 source types, bounded managers/subordinates, exclusive-access
  helpers and flat pin adapters are now included in the standard library.
- Incremental workspace reuse avoids repeated semantic and native compilation
  when exact or parser-proven trivia-only editor snapshots can be rebound safely.
- Common serialization, identity, graph traversal and compiler-session products
  have single typed owners, reducing duplicated Python compiler work without
  changing language or hardware semantics.
- Native and reference simulation handle wide packed values and shared DAGs
  with explicit complexity bounds; hierarchy and protocol execution continue to
  lower to the generic primitive simulation plan rather than Rust-side ZLang
  semantics.
- Future release workflows independently scan the exact CycloneDX inventory
  embedded in the binary native-simulation wheel and retain fail-closed advisory
  evidence alongside the existing structural, license, and dependency audits.
- GitHub releases again include the exact reviewed language-reference PDF from
  the tagged source tree, covered by release checksums and artifact attestation;
  the workflow never rebuilds the PDF.
- Release acceptance now stops each regression or performance pass after its
  first failure, and does not start later passes or publication after a failed
  gate.
- The reviewed VS Code packaging tool is updated to `@vscode/vsce 4.0.0`; its
  exact direct dependency and lockfile remain enforced by the editor audit.

### Fixed

- LSP live-edit snapshots no longer report dirty locked modules or request
  failures while related open project files are being edited, and current spans
  are retained for diagnostics and navigation.
- Child protocol member projection and aggregate protocol simulation now use
  the compiler-owned typed composition model consistently across reference,
  native and Direct-SV execution.

## 0.1.0a13 — 2026-09-23

Corrective release of the unchanged `0.1.0a12` compiler, native simulator,
LSP live editing and documentation payload. The persistent LSP symbol-cache
regression now inspects only the symbol-cache namespace, so the legitimate
incremental workspace parse cache cannot make repeated hosted release runs
order-dependent. Release and EDA validation remain on GitHub-hosted Ubuntu
runners.

## 0.1.0a12 — 2026-09-23

Corrective release of the unchanged `0.1.0a11` compiler, native simulator,
LSP live editing and documentation payload. Runtime scalability checks now run
in the dedicated serial performance gate instead of competing under the
parallel correctness regression. The pinned CodeQL and open-EDA setup actions
are updated to their reviewed Dependabot revisions. All release acceptance
remains on GitHub-hosted Ubuntu runners.

## 0.1.0a11 — 2026-09-22

Community alpha with a persistent native simulator, more reliable live editing,
and compiler scalability/correctness improvements. The Python reference
simulator and direct-SystemVerilog backend remain independent execution paths.

### Added

- `zlang sim` and the `zlang.sim` API support persistent simulation, batched
  events and VCD traces. The native Cranelift executor is distributed in an
  audited Linux x86-64 binary wheel (also usable on WSL2). macOS native wheels
  are deferred. The Community source tree and Python archives contain no
  Rust/Cranelift implementation; `--engine reference` remains available without
  the binary wheel.
- A structural synthesis witness suite covers 18 independent hardware patterns,
  including reductions, permutes, crossbars, compactors, CAM, FIR and CRC.
- A source-level `std.bus.axi4` preview adds five-channel types, bounded
  manager/subordinate controllers and flat pin adapters. It is not yet a
  validated drop-in AXI4 endpoint; `AXI4Lite` and `AXI4BurstSubset` retain
  their existing interfaces.

### Changed

- LSP live editing uses project-wide open-document snapshots and debounced
  diagnostics. Unsaved imported modules no longer surface stale-snapshot errors
  as completion or navigation failures.
- Exact callable simplification, semantic expression sharing, nested functional
  regions and Direct-SV DAG materialization reduce accidental elaboration and
  duplicated RTL without changing source-level hardware semantics.
- The `zlang` command now exposes simulation, verification, project locking and
  LSP subcommands while retaining the corresponding compatibility executables.
- The public installation and language documentation remains consolidated into
  the maintained reference, quick reference and one reviewed PDF. The released
  compiler is direct-SystemVerilog-only; private development and PDF-build
  collateral are not part of the Community snapshot.
- Mandatory public regression and open-EDA release gates now run on
  GitHub-hosted Linux runners. Fixed-seed PR cases and twice-daily full plus
  reproducible random regression retain failing sources, RTL and logs as
  Actions artifacts; no self-hosted runner is required.

### Fixed

- CSR hierarchy and emitter cases, typed immutable child bindings, and
  preserved memory read-data reset behavior found during ZTPU migration.
- CLI diagnostics retain source file, line, column and error category across
  multi-module project compilation.

## 0.1.0a10 — 2026-09-17

Documentation and release-governance correction with no compiler semantic or
RTL behavior change.

### Changed

- Corrected the Community baseline to identify published `v0.1.0a9`, name
  direct SystemVerilog as the sole production backend, and record Clash only as
  a retired pre-baseline experiment.
- Removed internal source-projection, release-checklist and future-product
  collateral from the Community repository while retaining the concise
  language references and reviewed PDF.
- Made future GitHub releases use the exact matching `CHANGELOG.md` section as
  curated release notes instead of an automatically generated pull-request
  list.

## 0.1.0a9 — 2026-09-17

Community alpha focused on a consolidated language reference, a lean current
VS Code/LSP distribution, and stronger reproducible release evidence. Compiler
language and RTL semantics are unchanged from `0.1.0a8`.

### Changed

- Consolidated the Community documentation into the maintained language
  reference, quick reference, and one reviewed PDF with the ZLang HDL cover on
  its title page. PDF build collateral is not included in the repository.
- Reduced the VS Code package to a deterministic runtime bundle, required the
  current supported VS Code line, and exercised Definition and References
  through the installed VSIX host.
- Tightened the source-tree, release metadata, reproducible-package,
  dependency, and hosted editor gates used to publish Community artifacts.

## 0.1.0a8 — 2026-09-16

### Changed

- Parser failures now retain a structured source span, so VS Code underlines
  the actual failing line instead of placing an otherwise correct diagnostic at
  the beginning of the file.
- Refreshed the verified open-source EDA matrix to Verilator 5.052, Yosys and
  SymbiYosys 0.69, and Icarus Verilog/VVP 14.0. Memory reset iterators are now
  block-local SystemVerilog loop variables, formal-aware selection freezes one tool-version
  snapshot per compiler configuration, and strict reset-synchronizer tests use
  one documented Verilator warning waiver without changing generated RTL.
- Consolidated LSP request/document validation, verification-bundle field
  decoding and safety verification/semantic-reference equivalence counterexample serialization behind single typed
  helpers. The independent numerical test oracles remain separate by design.
- Formal and optimization concepts now use descriptive names such as safety
  verification, semantic-reference equivalence and formal-aware selection in
  documentation, diagnostics, reports, cache namespaces and public test names.
  Older identity-bearing cache records fail closed under the renamed namespaces.
- Added non-publishing Makefile gates for static checks, focused/full tests,
  two-pass zero-skip release regression, exact-public-tree audits, pinned EDA
  inventory, editor tests and reproducible packaging. Packages are built from
  a fresh allow-listed Community export, preventing stale checkout `build/`
  files or private sources from entering wheel/sdist artifacts.
- **Breaking packed-ABI change:** indexed aggregates are now canonical
  LSB-first. `vec<N,T>[0]`, tuple `item0`, and `string<N>[0]` occupy the
  least-significant packed component, recursively; consequently
  `pack("AB") == 0x4241`. Raw bit numbering, `concat(high, low)`, first-declared
  struct fields at the MSB, and tagged-union tags at the MSB are unchanged.
  Manifests, physical/proof identities, simulation-state catalogs and cached
  artifacts from the previous packing schema are rejected rather than reused.
- Packaged AMD 7-Series FIR and signed-product DSP48E1 QoR was rerouted with
  Vivado 2024.2 against the new physical identities. The evidence generator now
  emits exact graph-keyed planner records, and `measured_required` again selects
  the verified DSP candidates without borrowing pre-migration measurements.

## 0.1.0a7 — 2026-09-15

### Added

- A complete installation guide for source and wheel installs, VS Code LSP
  wiring, OSS CAD Suite or separate Verilator/Yosys/SBY/Z3 setup, exact
  release-tested versions, and a real formal smoke test.
- First-class clock-domain ownership for registers, rules, concise FSMs,
  exact scalar pipelines, FIFO/memory/ROM resources, CSR state and compatible
  hierarchical children. Multi-clock modules now emit independent direct-SV
  sequential processes and one reset conditioner per physical domain.
- Domain provenance through dynamic combinational expressions, with explicit
  `sync_level`, `pulse_toggle`, `handshake` and `async_fifo` crossings as the
  only supported way to change provenance.
- Named same-clock read/write memory ports, bounded multiport physical planning,
  and explicit independent-clock `async_mem` 1W1R with domain-owned read state.
  Uniform compile-time `init VALUE` preserves generic reset and FPGA power-up
  initialization semantics without claiming analog collision guarantees.
- Community `zlang-lsp` and the independently packaged VS Code language client,
  with compiler-owned Definition/References, content-bound symbol shards and
  real installed-editor navigation acceptance.
- A tracked Community-only Qwen project skill with concise routing for `.zhl`
  authoring, compiler work, direct-SystemVerilog integration, optimization,
  formal verification, and standards-based conversion. The public projection
  requires the skill and its references while keeping it independent from the
  compiler and editor packages.

### Changed

- Consolidated duplicated source-origin codecs, signed DSP width calculation,
  constant-term extraction and semantic-reference equivalence expression traversal into shared compiler
  utilities without changing their serialized or arithmetic semantics.
- Scheduled-value and physical candidate identities now include resolved clock
  ownership. Existing packaged DSP48 QoR records were deterministically re-keyed
  to that identity schema; their measured Vivado values are unchanged.
- Canonical IR identity schema v14 records the resolved domain of child-output
  values, preventing hierarchy or inferred locals from erasing CDC provenance.
- Refreshed current-facing language, storage, standard-library, FFT, backend,
  and formal guides for the direct-SystemVerilog-only production policy, the
  current example-corpus manifest, and the shared e-graph/scheduler/resource
  responsibility split.
- Definition and References now share bounded multi-module top selection.
  References validates project-root bytes and candidate bounds instead of
  publishing stale or truncated sets; same-file enum and resource navigation
  retain exact compiler-owned identifier spans.

## 0.1.0a6 — 2026-09-11

### Changed

- Removed the retired Clash emitter, its hidden compatibility CLI, generated
  Haskell artifacts, packaging surface, test suite, and tool discovery. Direct
  SystemVerilog is now the only production RTL backend in both policy and code.
- Retired executable cross-backend comparison without reusing its name for
  another relation. Safety verification, direct-SV semantic-reference
  equivalence, and formal-aware selection remain supported.
- Release acceptance now requires zero skipped tests and no GHC/Clash tooling.

## 0.1.0a5 — 2026-09-11

### Added

- Backend-independent scheduled value graphs for deterministic physical
  partitioning of supported pure scalar `pipeline(N)` expressions.
- Exact typed arithmetic e-graph alternatives and bounded Xilinx 7-Series
  DSP48E1 covering for multiply, add/sub, preadd and signed-product chains.
- Per-stage pipeline reports with stable operation identities, balancing
  delays, cost provenance and selected resource configuration.

### Changed

- Direct SystemVerilog is the sole production RTL backend. The public Clash
  output options and `zlang-compare-backends` command are retired; the legacy
  emitter remains internal compatibility code only.
- formal-aware selection and compiler-owned selected-candidate equivalence now use the direct-SV
  semantic-reference equivalence route. retired cross-backend equivalence is retained only as unavailable historical schema data.
- Exact `pipeline(N)` scheduling is deferred until target/profile planning,
  preserving semantic latency while allowing real internal register cuts.

### Fixed

- Formal observation outputs can be added to a staged direct-SV datapath
  without invalidating its single scheduled output or changing production RTL.
- Unsigned DSP operand legality accounts for the required physical sign bit,
  and malformed same-stage dependency cycles are rejected deterministically.
- Generic Fmax is derived from the scheduled graph or remains unknown instead
  of using a fabricated constant estimate.

## 0.1.0a4 — 2026-09-10

### Added

- A concise language quick reference for coding agents and experienced users,
  linked from the full guide and checked against the current compiler surface.
- Shared compiler utilities for deterministic subprocess execution, backend
  binding identities, pipeline constraints and generated Clash signal logic.

### Changed

- `implement { ... intent { ... } }` is now the single scalar automatic
  implementation-policy form. Exact `pipeline(N)`, explicit `choice`, and the
  ready/valid `transform pipeline(auto)` form remain supported.
- Retired scalar `pipeline(auto)`, `architecture(auto)`, and `explore` spellings
  now produce deterministic migration diagnostics instead of maintaining
  parallel policy paths.
- Consolidated the former pipeline, architecture, and combined-exploration
  examples into one runnable implementation-intent source while preserving
  their distinct typed designs and candidate sets.

### Fixed

- Candidate discovery and formal evidence now follow the exact selected
  implementation identity, including bounded diagnostics for impossible
  resource policies and source-independent evidence identities.
- Clash catalog-only alternatives can no longer leak into selected generated
  RTL, and explicit positive latency intent consistently gates pipeline
  candidate generation.

## 0.1.0a3 — 2026-09-08

Community alpha with mathematical/formal examples and a downloadable lexical
editor package. Compiler semantics, license terms and the Community Baseline
remain unchanged; publication is subject to `RELEASING.md`.

### Added

- A reproducible eight-product datapath tutorial comparing one-cycle, balanced
  architecture and four-stage `explore` implementations. Recorded Vivado
  out-of-context timing uses the same device and 10 ns constraint; it is not a
  board-level timing guarantee.
- Separate semantic-reference and retired cross-backend bounded checks for the
  pipelined example, plus deliberate arithmetic and latency mutations. BMC
  remains bounded evidence; the separately timed-out architecture route
  remains explicitly `unknown`.
- A static VS Code extension for `.zhl`, independently versioned 0.1.0, with
  compiler-checked snippets, real TextMate/Oniguruma tests and three optional
  highlighting styles. No LSP, compiler runtime or telemetry is included.
- Audited VSIX and audit JSON assets in GitHub releases, covered by checksums
  and exact-tag workflow attestation. Marketplace/Open VSX publication is not
  part of this release.

### Fixed

- Refresh the immutable public-tree manifest for the pinned `setup-node` v7
  Dependabot update, preserving the selected Node.js 22.23.2 toolchain.
- Gate editor release packaging on a fresh advisory audit of all locked npm
  build dependencies as well as static package/license validation.

## 0.1.0a2 — 2026-09-08

Corrective Community alpha release cut; publication remains subject to every
gate in `RELEASING.md`. All compiler capabilities and fixes below are retained.

### Fixed

- Pin the patched installer used by release builds and fresh package installs.
- Audit the exact published dependency inventory, including installer tooling,
  before generating attestations or uploading release artifacts. Findings,
  skipped dependencies and incomplete/malformed reports fail the release gate.
- The preceding signed `v0.1.0a1` attempt was cancelled before GitHub Release
  publication because its inventory included vulnerable installer tooling.
  Its signed tag is retained unchanged; no compiler/runtime vulnerability was
  found by that audit.

## 0.1.0a1 — 2026-09-08 (release attempt cancelled)

First Community alpha release cut. The signed tag exists, but the GitHub
Release was not published; the installer inventory gate is corrected in a2.

### Added

- Initial experimental alpha of the ZLang HDL compiler.
- Public release, security, contribution, support, and provenance policies.
- The 2026-09 Community Baseline retains every included compiler capability.
  Future CSR C/C++ and UVM helper generators are classified Enterprise, not
  implemented additions; existing CSR and simulation exports remain Community.
- Typed semantic and canonical IR, simulation, Clash and direct-SystemVerilog
  backends, compiler-owned standard library, project locking, manifests, and
  bounded optimization and verification workflows.
- Real-design validation including DMA, standard-bus CSR paths, fixed-point FIR,
  FFT512, and an attributed IEEE 802.11a transmitter project.
- Four runnable formal examples and a tutorial covering invariant proofs,
  a deliberately seeded rare-input counterexample, scoped assumptions,
  bounded ready/valid safety, covers and immutable verification-bundle replay.
- Source-authored bounded AXI burst reader/writer helpers, scalable replicated
  two-read/one-write banked storage composition, and simulation-only state
  preload/inspection by stable semantic identity (ZL-003, ZL-005, and ZL-006).
- Source-authored, full-width AHB-Lite-to-RegBus support with the standard
  pipelined address/data relationship, two-cycle ERROR responses, and an
  active-low asynchronous-assert/synchronized-release reset contract.

### Changed

- Byte-masked writable memories now accept arbitrary positive packed widths;
  the mask has `ceil(width/8)` lanes and a partial most-significant lane affects
  only live bits.
- Writable memories can explicitly select combinational or registered reads and
  independently preserve or clear contents/read results on reset (ZL-002).
- Private RTL names use collision-safe hierarchy-local identifiers with single
  underscore separators; public top/port ABI and semantic identities stay intact.
- Callable representative selection and lazy parser construction reduce measured
  Wi-Fi compilation and CLI startup overhead without changing generated RTL.

### Fixed

- Preserve statically proved unsigned ranges through registered aggregate field
  projections used for runtime vector reads and element updates (ZL-001).
- Preserve typed signed right-shift and ordered-comparison behavior in direct
  SystemVerilog, the semantic-reference renderer, and formal predicates
  (ZL-012 and ZL-014).
- Deduplicate shared child specializations by their reachable callable closure,
  independent of unrelated parent-visible functions (ZL-015).
- Support recursive `when`/`else when`/`else` inside one atomic action group,
  including storage readiness, output conflicts, and scheduler/formal behavior
  (ZL-016).
- Preserve rule/state emission in standalone and composed direct-SystemVerilog
  dispatch, with emission-local hierarchy reuse (ZL-017).
- Use the actual effective reset for formal-only rule-fire observations;
  preserve recursive wrapper locators and avoid packed/leaf naming collisions.
- Limit manually dispatched dedicated EDA jobs to this repository's trusted main.
- Validate the signed tag and its main-branch target before release jobs use
  the dedicated self-hosted EDA runner.
- Isolate CLI diagnostic test inputs from the source tree so parallel release
  checks cannot mistake temporary inputs for missing published files.

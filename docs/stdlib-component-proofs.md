# Formally verified standard-library contracts

The table lists exact specializations proved on the emitted Direct-SV. Each
proof runs through SymbiYosys and ABC PDR. A separate SMTBMC/Z3 run must
produce a counterexample for the indicated fault. The daily campaign records
results and retains the solver inputs, logs, and traces.

| Component | Specialization | Proved contract | Detected fault |
| --- | --- | --- | --- |
| `RvFirFixedExact` | Two taps `[0.5, -1.5]`, signed `fixed<3,1>` samples and coefficients | Exact output matches an independent integer convolution. Accepted samples advance history, stalls hold the valid result, and synchronous reset clears history and pending state. | Reversed sign of the second coefficient. |
| `Pwm16` | `PERIOD=4,DUTY=2` | Phase matches an independent modulo-four counter through reset, disable and wrap. The pin matches the duty window with enable and external reset gating. | Duty set to one instead of two. |
| `secded_encode` and `secded_decode` | Extended Hamming (8,4), `K=4,Q=3,R=3,H=7` | Exact codeword layout, clean decoded payload, all single-bit corrections and all distinct double-bit detections for every binary payload. Double-bit results are flagged invalid. | Second flipped bit on the single-error path. |
| `RvFifo` | `T=u3,D=2` | Independent shift queue checks ready, valid and the oldest payload on every valid cycle, including stall, full replacement and reset. | One corrupted output payload bit. |
| `SocSram32` | `WORDS=2`, `RegBus<32,32>`, generic Direct-SV storage | Byte strobes update only selected lanes. Unaligned or out-of-range requests return errors and do not write. Stored bytes survive reset, and pending read responses hold the accepted address across stalls. | Ignored strobes, bypassed range or alignment check, clearing storage on reset, or reading a live request address while a response is pending. |
| `RvCrc32Byte` | CRC-32/ISO-HDLC, byte beats with `last` | Independent serial reference checks each valid checksum, byte order, frame restart, reset, and backpressure, including accepting a byte while retiring the previous result. | One bit changed in the reflected polynomial. |
| `StorageDualPortMemory` | `T=u3,N=2,AW=1`, generic Direct-SV storage | Both ports read the old word on a same-address read/write collision and hold their previous output when read is disabled. Port A wins simultaneous writes to the same address. Synchronous reset clears storage and both read results. | Write-first on either port, port B winning a collision, or retaining memory contents or a read result on reset. |
| `BasicPeripheralTarget32` | `RegRequest<32,32>`, `RegResponse<32>` | Accept and response handshake match an independent one-entry response model. Each acceptance captures data and error, clears erroneous data, and retains the snapshot across stalls. | Substituting live read data for the captured response. |

The stateful proofs assume an initial synchronous reset edge. Later reset,
enable, ready, valid and payload inputs remain symbolic. The SECDED proof
is combinational and has no input assumptions. Properties apply to binary
RTL. Other parameterizations, SECDED stream wrappers, asynchronous FIFO,
vendor-specific implementations, timing and physical behavior have their
own qualification requirements.

The SRAM reference starts with zeroed words, matching the generic RTL's
explicit initialization. It tracks an arbitrary byte lane, which proves the
result for every byte without assuming correspondence with the DUT's memory.
This contract covers logical SRAM behavior; physical BRAM initialization is
qualified separately.

Run the contracts and mutation checks locally using the pinned formal
tools from the [formal coverage guide](stdlib-formal-coverage.md):

```sh
.venv/bin/python -m pytest -p tools.pytest_no_skips -q \
  -o junit_family=legacy --junitxml=build/component-proofs.xml \
  --basetemp=build/component-proofs \
  tests/integration/test_stdlib_component_proofs.py
```

The [daily workflow](../.github/workflows/daily-regression.yml) runs these
cases with the existing formal suite. Its [coverage ledger](stdlib-formal-coverage.md)
requires matching source, transitive library, compiler and test recipe
hashes. It publishes each successful receipt with the selected IR, emitted
RTL, harness and solver-input identities, tool versions and mutation outcome.
For FIFO, the earlier bounded depth-six check of
`FrameBeat<u8,u2>,D=4` still runs in the same nightly job.

## Daily campaign and replay

The [daily regression workflow](../.github/workflows/daily-regression.yml) runs
formal alongside random stress at 03:17 and 15:37 UTC. The canonical shard
runs all admitted ledger cases. The seeded shard currently varies PWM duty
and dual-port RAM payload width. Its seed comes from the random master seed
and schedule slot. Solver and engine qualification retains its own nightly job.

The campaign artifact includes the outcome, both shard identities, each
module's disposition, and the seeded specializations. A declaration with an
open proof gap has a source-area owner and a reason in the ledger. An unknown
result or a missing shard leaves the check red. Solver logs and counterexamples
remain in the shard artifacts.

For a manual recovery run on public main, copy the **Formal seed** from the
workflow summary when reproducing a previous selection.

```sh
gh workflow run daily-regression.yml --ref main \
  -f formal_only=true -f formal_seed="$FORMAL_SEED"
```

Use the original workflow's **Re-run all jobs** action for the exact original
commit. A new dispatch on main uses main's current revision. Re-running just
failed shards does not publish a complete campaign for that attempt.

The next scheduled run checks the elapsed time since the previous complete
campaign. It emits a warning when the gap exceeds 24 hours or there is no
prior complete campaign. GitHub may delay or drop scheduled runs.

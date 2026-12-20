from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import shutil
import subprocess

import pytest

from zlang.backend.manifest import BackendArtifact
from zlang.backend.systemverilog.emitter import (
    SystemVerilogEmissionError,
    emit_artifact,
)
from zlang.compiler import compile_source


ROOT = Path(__file__).resolve().parents[2]
VERILATOR = shutil.which("verilator")

# Captured after the always-leaf public-top ABI, explicit internal-driver
# normalization, connection-owned request/response admission/accounting, and
# inline selected-top boundary, hierarchy-local naming schema v2, and exact
# selected-value normalization schema v3, functional-region emission schema
# v3, Direct-SV DAG schema v1, backend typed-constant-folding schema v1, and
# hierarchy-local naming schema v3. The constant folder preserves typed values
# while compacting exact extended constants, so both the affected RTL text and
# its manifest are intentionally captured below. The AXI/CSR case retains shared nodes
# once while inlining single-use nodes; the other RTL bodies remain unchanged.
# ZL-048 makes child specialization suffixes declaration/binding/content-owned
# instead of parent-context-owned, and readable private FSM naming advances the
# naming schema to v5.  A baseline/current byte diff proved that the four RTL
# bodies below differ only in those child module/instance suffixes; binding
# counts and public ports are unchanged.
# ZL-050 makes reusable standard-bus children inherit the enclosing exact
# clock/reset contract.  For the AXI/CSR witness this changes only the private
# child-specialization suffixes (and the corresponding binding paths); a
# baseline/current byte diff proved that ports, logic, reset branches, and the
# 77-binding public shape are unchanged.
# They cover ready/valid hierarchy (including legal full-buffer simultaneous
# pop/push and reset-suppressed public handshakes), unbuffered
# request/response, directional request/response FIFOs with a stateful
# mixed-port child, and source-authored aggregate bus/CSR hierarchy.
# The concise-example pass changed only source-owned binding locations for
# ProtocolTop and SimpleDMA. Their RTL digests and binding counts remain fixed;
# the JSON digests below deliberately bind the updated source-map origins.
# ZL-066 gives packed struct fields explicit typed sizes. A legacy/current
# renderer audit reproduced every prior digest: only those casts changed RTL,
# with artifact/build hash links changing in manifests. Public ABI, origins,
# semantic bindings and their counts are unchanged; ProtocolTop is byte-stable.
# The source-owned bus correctness fixes retain the AXI-Lite grant while
# stalled, zero unused read write-data/masks, and honor the CSR byte-zero
# strobe. Replaying the previous bus sources reproduced all four old RTL/JSON
# digests exactly. Only AxiCsrTop changes: its 77 bindings are identical apart
# from artifact_hash, and the three other controls remain byte-identical.
# ZL-078 seals compound child inputs with stateless typed wires before the
# instance boundary. Replaying the previous composed owner reproduced all
# four old RTL/manifest digests exactly. Only AxiCsrTop gains those wires;
# its public ABI, source maps and 77 bindings remain fixed apart from
# artifact hashes. The other three controls remain byte-identical.
# The static-slice correctness repair selects named values directly and seals
# compound slice sources in exact-width temporaries. Replaying only those two
# historical owners reproduces all four previous RTL/manifest digests. Only
# AxiCsrTop changes; all 77 bindings, source locations and public ports remain
# identical apart from artifact/build hashes. The other three controls retain
# their byte-exact captures.
# The RegBus declaration cleanup changes only two AxiCsrTop child module
# suffixes. The parent/current RTL matches after those names are normalized,
# and all 77 bindings match after dropping the artifact hash.
# Explicit wire nets on module inputs change only the RTL spelling and
# linked artifact/build hashes. All four binding sets retain their source maps.
# Fixed-width concat operands and bitcasts omit redundant casts. The complete
# AXI/CSR RTL remains equivalent and its manifest changes only artifact and
# build hashes, including the artifact hashes carried by its bindings.
# SimpleDMA uses one typed width boundary for its modulo additions.
EXPECTED_ARTIFACTS = {
    ("hierarchical_protocol.zhl", "ProtocolTop"): (
        "14044d010969be6938b1e084f7499a1c55eb9c58f33c9bda7172b00a306d5e7b",
        "ff09dda1f62914a8885165f0defcb293a3d03dd1a62602ad65149b3be71e1475",
        19,
    ),
    ("hierarchical_request_response.zhl", "HierarchicalRequestResponse"): (
        "3a4b9fb34f884543b28ea96d4425b81816cf7b474cd9078ae0113d00445079f4",
        "cd1bf5d10baa44bd0ff54531c64269114248886652a3910e566c436e99f4cfd0",
        27,
    ),
    ("simple_dma.zhl", "SimpleDMA"): (
        # Request/response buffers retain their frozen conservative admission
        # rule and therefore use the explicitly distinct helper family after
        # ordinary ready/valid FIFOs gained full pop/push replacement.
        "bebf41a948120b2567f68bb9af7c0253b8a4c6b0ca0a864a3cd06b672c322518",
        "614b692f9be295026298cc565295c60d7fba2ca04a9272a3c7d70dbed5b98595",
        29,
    ),
    ("axi_csr_top.zhl", "AxiCsrTop"): (
        "612c335c94328546315fa7ed8fac42509c940e8572de32e63cd3ba4ad9ec8ffa",
        "2a1054cccab7711da5ed78e0609b2865fed869ca9bf989f17b1c262503969ad1",
        77,
    ),
}


def _artifact(example: str, top: str) -> BackendArtifact:
    module = compile_source(
        (ROOT / "examples" / example).read_text(),
        top=top,
    ).ir
    return emit_artifact(module)


@pytest.mark.parametrize(("example", "top"), tuple(EXPECTED_ARTIFACTS))
def test_composed_extraction_preserves_sv_artifact_and_binding_bytes(
    example: str,
    top: str,
) -> None:
    artifact = _artifact(example, top)
    expected_hash, expected_json_hash, expected_bindings = EXPECTED_ARTIFACTS[
        (example, top)
    ]

    assert hashlib.sha256(artifact.text.encode()).hexdigest() == expected_hash
    assert artifact.artifact_hash == expected_hash
    assert len(artifact.bindings) == expected_bindings
    encoded = artifact.to_json()
    assert hashlib.sha256(encoded.encode()).hexdigest() == expected_json_hash
    restored = BackendArtifact.from_json(encoded)
    assert restored.to_json() == encoded
    assert restored.bindings == artifact.bindings


def test_composed_boundary_rejects_misaligned_child_elaboration() -> None:
    module = compile_source(
        (ROOT / "examples" / "hierarchical_protocol.zhl").read_text(),
        top="ProtocolTop",
    ).ir
    malformed = replace(module, children=module.children[:-1])

    with pytest.raises(
        SystemVerilogEmissionError,
        match="typed children.*elaborated instances",
    ):
        emit_artifact(malformed)


@pytest.mark.skipif(VERILATOR is None, reason="Verilator is required")
@pytest.mark.parametrize(("example", "top"), tuple(EXPECTED_ARTIFACTS))
def test_extracted_composed_sv_is_strict_verilator_lint_clean(
    example: str,
    top: str,
    tmp_path: Path,
) -> None:
    artifact = _artifact(example, top)
    rtl = tmp_path / f"{top}.sv"
    rtl.write_text(artifact.text)
    completed = subprocess.run(
        (
            VERILATOR or "verilator",
            "--lint-only",
            "-Wno-DECLFILENAME",
            "-Wno-UNUSED",
            "-Wno-UNDRIVEN",
            "--top-module",
            top,
            str(rtl),
        ),
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_sized_slices_and_literals_do_not_repeat_casts() -> None:
    source = """
    module CastWidths {
        in raw : bits<32>
        out sign_extended : s32
        out joined : u32
        out low : bits<12>
        sign_extended = extend<32>(bitcast<s12>(raw[31:20]))
        joined = bitcast<u32>(concat(raw[31:12], zeros<12>))
        low = raw[11:0]
    }
    """
    rtl = emit_artifact(compile_source(source).ir).text
    assert "assign sign_extended = 32'($signed(raw[31:20]));" in rtl
    assert "assign joined = {raw[31:12], 12'd0};" in rtl
    assert "assign low = raw[11:0];" in rtl


def test_unsigned_sums_emit_one_width_boundary_per_addition() -> None:
    counter = _artifact("counter.zhl", "Counter").text
    simple = _artifact("add.zhl", "Add").text
    extended = _artifact("extended_add.zhl", "ExtendedAdd").text
    mapped = _artifact("mapped_sum.zhl", "MappedSum").text

    assert "count <= 8'(count + 8'd1);" in counter
    assert "assign y = 9'(a + b);" in simple
    assert "assign y = {{7{1'b0}}, 9'(a + b)};" in extended
    assert (
        "assign y = 11'(10'(9'(values[0] + values[0]) + 9'(values[1] + values[1]))"
        " + 10'(9'(values[2] + values[2]) + 9'(values[3] + values[3])));"
    ) in mapped

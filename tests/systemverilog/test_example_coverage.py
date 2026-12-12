from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from zlang.backend.systemverilog import (
    emit_experimental,
)
from zlang.compiler import compile_file
from zlang.ir.interfaces import RequestResponseRole
from zlang.opt import OptimizationStage, lower, restore
from zlang.parser import parse


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
EXCLUDED_EXAMPLE_PREFIXES = (
    "projects/80211ad_phylayer/",
    "projects/80211ad_phylayer_from_public/",
)
EXCLUDED_EXAMPLE_FILES = frozenset({"structural/test.zhl"})
INITIALIZED_INTERNAL_WIRE = re.compile(r"(?m)^[ \t]*wire\b[^;\n]*=")
EXAMPLE_CATALOG = EXAMPLES / "README.md"
DECLARATIVE_CORPUS_SIZE_EXCEPTIONS = frozenset({"all_syntax.zhl"})
MAX_REVIEWABLE_EXAMPLE_LINES = 400


def _assert_explicit_internal_drivers(text: str, context: str) -> None:
    match = INITIALIZED_INTERNAL_WIRE.search(text)
    assert match is None, f"{context}: declaration assignment {match.group(0)!r}"


@dataclass(frozen=True)
class ChildExpectation:
    diagnostic: str
    witness_top: str
    witness_relative: str | None = None


CHILD_OR_TEMPLATE_ONLY = {
    ("soc/src/addresses.zhl", "SocMappedFabric"): ChildExpectation(
        "unknown pure function 'producer'", "SocSelfTestBoard", "soc/src/demo.zhl",
    ),
    ("soc/src/fabric.zhl", "SocDemoFabric"): ChildExpectation(
        "unresolved compile-time parameter 'ROM_BASE'", "SocSelfTestBoard", "soc/src/demo.zhl",
    ),
    ("soc/src/firmware.zhl", "SocFirmwareBootLed"): ChildExpectation(
        "unresolved compile-time parameter 'TICK_CYCLES'", "SocFirmwareOrangeCrabBoard",
    ),
    ("ztpu_banked_memory.zhl", "ZtpuMemoryReplica"): ChildExpectation(
        "parameter constraint cannot be discharged.*runtime value 'D'",
        "ZtpuBankedMemory",
    ),
    ("ztpu_banked_memory.zhl", "ReplicatedBanked2R1W"): ChildExpectation(
        "parameter constraint cannot be discharged.*runtime value 'BANKS'",
        "ZtpuBankedMemory",
    ),
    ("fft/sdf_stage_numeric.zhl", "FFTSDFStageNumeric"): ChildExpectation(
        "unknown type 'S'", "FFTSDFStageNumericD4"
    ),
    ("simple_dma.zhl", "TransferEngine"): ChildExpectation(
        "request/response interfaces require a module clock and reset",
        "SimpleDMA",
    ),
    (
        "projects/80211a_transmitter/src/ifft_library.zhl",
        "IFFT64DIFStageExactDualBank",
    ): ChildExpectation(
        "unknown type, module, or protocol 'Complex'",
        "IFFT64DIFStageExactD4",
    ),
    (
        "projects/80211a_transmitter/src/conv_encoder.zhl",
        "IeeeConvolutionalEncoder24",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketEncoderInterleaver24",
        "projects/80211a_transmitter/src/interleaver.zhl",
    ),
    (
        "projects/80211a_transmitter/src/interleaver.zhl",
        "IeeeInterleaver48",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketEncoderInterleaver24",
    ),
    (
        "projects/80211a_transmitter/src/interleaver.zhl",
        "IeeeEncoderInterleaver24",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketEncoderInterleaver24",
    ),
    (
        "projects/80211a_transmitter/src/scrambler.zhl",
        "IeeeDataScrambler24",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketFramerScrambler24",
        "projects/80211a_transmitter/src/scrambler.zhl",
    ),
    (
        "projects/80211a_transmitter/src/ifft.zhl",
        "IeeeIFFTFramedOutputBoundary",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeeFramedIFFT64Raw",
    ),
    (
        "projects/80211a_transmitter/src/ifft.zhl",
        "IeeeIFFTInputStrip",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeeFramedIFFT64Raw",
    ),
    (
        "projects/80211a_transmitter/src/ifft.zhl",
        "IeeeIFFTOutputAttach",
    ): ChildExpectation(
        "top-level input 'frame_meta' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeeFramedIFFT64Raw",
    ),
    (
        "projects/80211a_transmitter/src/ifft.zhl",
        "IeeeFramedIFFT64",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeeFramedIFFT64Raw",
    ),
    (
        "projects/80211a_transmitter/src/mapper.zhl",
        "IeeeMapper64",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketMapper64",
    ),
    (
        "projects/80211a_transmitter/src/mapper.zhl",
        "IeeeMapperSerializer64",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketMapper64",
    ),
    (
        "projects/80211a_transmitter/src/mapper.zhl",
        "IeeeMapperStream64",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketMapper64",
    ),
    (
        "projects/80211a_transmitter/src/mapper.zhl",
        "IeeeMappedSampleToIFFT64",
    ): ChildExpectation(
        "top-level input 'input' cannot expose (?:enum type|type .* because it contains an enum-valued field)",
        "IeeePacketMapper64",
    ),
}


DIRECT_UNSUPPORTED: dict[tuple[str, str], str] = {}


def _roots():
    for path in sorted(EXAMPLES.rglob("*.zhl")):
        relative = path.relative_to(EXAMPLES).as_posix()
        if (
            relative in EXCLUDED_EXAMPLE_FILES
            or relative.startswith(EXCLUDED_EXAMPLE_PREFIXES)
        ):
            continue
        source = path.read_text()
        syntax = parse(source)
        for module in (*syntax.submodules, syntax):
            yield path, relative, source, module.name


def _is_documented_example(path: Path, relative: str, catalog: str) -> bool:
    if f"`{relative}`" in catalog or f"]({relative})" in catalog:
        return True
    for parent in path.parents:
        if parent == EXAMPLES:
            break
        owner_readme = parent / "README.md"
        if not owner_readme.is_file():
            continue
        owner_relative = path.relative_to(parent).as_posix()
        owner_text = owner_readme.read_text()
        return (
            f"`{owner_relative}`" in owner_text
            or f"]({owner_relative})" in owner_text
        )
    return False


def test_public_example_sources_have_documented_ownership_and_bounded_size() -> None:
    catalog = EXAMPLE_CATALOG.read_text()
    checked: set[str] = set()
    for path in sorted(EXAMPLES.rglob("*.zhl")):
        relative = path.relative_to(EXAMPLES).as_posix()
        if (
            relative in EXCLUDED_EXAMPLE_FILES
            or relative.startswith(EXCLUDED_EXAMPLE_PREFIXES)
        ):
            continue
        assert _is_documented_example(path, relative, catalog), (
            f"{relative} is neither listed in examples/README.md nor owned by "
            "a focused directory README"
        )
        line_count = len(path.read_text().splitlines())
        if relative not in DECLARATIVE_CORPUS_SIZE_EXCEPTIONS:
            assert line_count <= MAX_REVIEWABLE_EXAMPLE_LINES, (
                f"{relative} has {line_count} lines; split a real project by "
                "domain ownership or document a reviewed declarative exception"
            )
        checked.add(relative)

    assert "add.zhl" in checked
    assert "projects/80211a_transmitter/src/transmitter.zhl" in checked
    assert not any(
        relative in EXCLUDED_EXAMPLE_FILES
        or relative.startswith(EXCLUDED_EXAMPLE_PREFIXES)
        for relative in checked
    )


@cache
def _direct_result(path: Path, top: str):
    # File-backed compilation is part of this exhaustive corpus contract:
    # project examples may import sibling modules through their zlang.toml
    # namespace, which a detached source string deliberately cannot resolve.
    return compile_file(path, top=top)




@pytest.mark.parametrize(
    ("relative", "top"),
    (
        ("hierarchical_request_response.zhl", "Requester"),
        ("hierarchical_request_response.zhl", "Responder"),
        ("simple_dma.zhl", "MemoryModel"),
        ("multichannel_dma.zhl", "DMAMemoryModel"),
    ),
)
def test_request_response_role_survives_canonical_round_trip(
    relative: str,
    top: str,
) -> None:
    result = _direct_result(EXAMPLES / relative, top)
    restored = restore(lower(result.ir, stage=OptimizationStage.HIGH_LEVEL))
    assert restored == result.ir
    expected_role = (
        RequestResponseRole.REQUESTER
        if top == "Requester"
        else RequestResponseRole.RESPONDER
    )
    assert result.ir.request_responses[0].role is expected_role
    assert all(
        assignment.target is result.ir.request_responses[0]
        for assignment in result.ir.assignments
        if assignment.target.name == result.ir.request_responses[0].name
    )


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator is required")
@pytest.mark.toolchain_smoke
@pytest.mark.exhaustive_toolchain
def test_every_standalone_supported_example_root_passes_strict_lint(tmp_path: Path) -> None:
    checked: set[tuple[str, str]] = set()
    for path, relative, _, top in _roots():
        key = (relative, top)
        if key in CHILD_OR_TEMPLATE_ONLY or key in DIRECT_UNSUPPORTED:
            continue
        generated = emit_experimental(_direct_result(path, top).ir)
        _assert_explicit_internal_drivers(generated, f"{relative}::{top}")
        output = tmp_path / f"{len(checked):03d}_{top}.sv"
        output.write_text(generated)
        completed = subprocess.run(
            (
                "verilator", "--lint-only", "-Wno-DECLFILENAME",
                "-Wno-UNUSED", "-Wno-UNDRIVEN", "--top-module", top,
                str(output),
            ),
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, (
            f"{relative}::{top}\n{completed.stderr}"
        )
        checked.add(key)
    assert ("add.zhl", "Add") in checked
    assert not any(
        relative in EXCLUDED_EXAMPLE_FILES
        or relative.startswith(EXCLUDED_EXAMPLE_PREFIXES)
        for relative, _top in checked
    )

"""Report exact stdlib formal coverage without treating absence as success.

The parser owns declaration discovery.  Evidence is intentionally a small,
reviewed table of executable test cases, not an inference from names or prose.
Nightly CI runs those cases before publishing this inventory as an artifact.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Mapping
from xml.etree import ElementTree

from zlang._version import __version__
from zlang.formal import FormalToolchainContext
from zlang.parser import parse


ROOT = Path(__file__).resolve().parents[1]
STDLIB = ROOT / "stdlib"

# A status applies only to the exact contract and specialization named here.
# New declarations are automatically reported as unverified, never as proven.
EVIDENCE: dict[str, dict[str, str]] = {
    "std.bus.axi4::function:axi4_response_is_error": {
        "status": "proven",
        "proof_level": "proven",
        "case": "tests/integration/test_stdlib_axi4_z3.py::"
        "test_axi4_response_code_contract_and_mutation_with_z3",
        "contract": "all four bits<2> response codes",
        "specialization": "response:bits<2>",
        "mode": "prove",
        "depth": "3",
        "assumptions": "initial reset; no AXI environment assumption",
    },
    "std.bus.axi4::function:axi4_address_valid": {
        "status": "partial",
        "proof_level": "bounded-pass:4",
        "case": "tests/integration/test_stdlib_axi4_z3.py::"
        "test_axi4_address_legality_size_implication_with_z3",
        "contract": "legal address implies size zero for an 8-bit data bus",
        "specialization": "AW=8,DW=8,IW=1",
        "mode": "bmc",
        "depth": "4",
        "assumptions": "initial reset; no AXI environment assumption",
    },
    "std.bus.axi4_subordinate::module:AXI4ReadSubordinate": {
        "status": "partial",
        "proof_level": "proven",
        "case": "tests/integration/test_stdlib_axi4_z3.py::"
        "test_axi4_read_subordinate_stability_and_mutation_with_z3",
        "contract": "held R payload/valid stability under backpressure",
        "specialization": "AW=8,DW=8,IW=1,D=2,BW=1",
        "mode": "prove",
        "depth": "6",
        "assumptions": "initial reset and fixed legal request/backend beat in harness",
    },
    "std.stream.core::module:RvRegisterSlice": {
        "status": "partial",
        "proof_level": "proven",
        "case": "tests/integration/test_stdlib_stream_z3.py::"
        "test_register_slice_ready_valid_proof_and_mutation",
        "contract": "ready/valid output stability for T=u8",
        "specialization": "T=u8",
        "mode": "prove",
        "depth": "4",
        "assumptions": "initial reset and generated input ready/valid contract",
    },
    "std.stream.core::module:RvMux2": {
        "status": "partial",
        "proof_level": "bounded-pass:3",
        "case": "tests/integration/test_stdlib_stream_z3.py::"
        "test_combinational_router_contract_and_mutation_with_z3[mux]",
        "contract": "selected payload plus selected valid/backpressure routing",
        "specialization": "T=u8",
        "mode": "bmc",
        "depth": "3",
        "assumptions": "initial reset and generated input ready/valid contracts",
    },
    "std.stream.core::module:RvDemux2": {
        "status": "partial",
        "proof_level": "bounded-pass:3",
        "case": "tests/integration/test_stdlib_stream_z3.py::"
        "test_combinational_router_contract_and_mutation_with_z3[demux]",
        "contract": "selected valid plus selected-sink backpressure routing",
        "specialization": "T=u8",
        "mode": "bmc",
        "depth": "3",
        "assumptions": "initial reset and generated input ready/valid contracts",
    },
    "std.stream.core::module:RvSkidBuffer": {
        "status": "partial",
        "proof_level": "bounded-pass:6",
        "case": "tests/integration/test_stdlib_stream_z3.py::"
        "test_bounded_fifo_ready_valid_and_mutation[stream_skid_buffer-skid]",
        "contract": "ready/valid output stability for T=u8,D=2",
        "specialization": "T=u8,D=2",
        "mode": "bmc",
        "depth": "6",
        "assumptions": "initial reset and generated input ready/valid contract",
    },
    "std.bus.axi_burst::module:AXI4BurstReader": {
        "status": "partial",
        "proof_level": "bounded-pass:6",
        "case": "tests/integration/test_ztpu_axi_burst.py::"
        "test_root_ready_valid_safety_verification_executes_with_real_sby_z3"
        "[ZtpuAxiBurstReader64x32-expected_assertions0]",
        "contract": "root ready/valid safety in 64x32 ZTPU reader composition",
        "specialization": "AW=64,DW=32,LW=16",
        "mode": "bmc",
        "depth": "6",
        "assumptions": "initial reset and generated input ready/valid contract",
    },
    "std.bus.axi_burst::module:AXI4BurstWriter": {
        "status": "partial",
        "proof_level": "bounded-pass:6",
        "case": "tests/integration/test_ztpu_axi_burst.py::"
        "test_root_ready_valid_safety_verification_executes_with_real_sby_z3"
        "[ZtpuAxiBurstWriter64x32-expected_assertions1]",
        "contract": "root ready/valid safety in 64x32 ZTPU writer composition",
        "specialization": "AW=64,DW=32,LW=16",
        "mode": "bmc",
        "depth": "6",
        "assumptions": "initial reset and generated input ready/valid contract",
    },
}

# The stateful proofs check reset as modeled by the actual public interface.
# Their only environment assumption is an initial reset edge.
COMPONENT_PROOFS = {
    "std.dsp.fir::module:RvFirFixedExact": (
        "fir", "SW=3,SF=1,CW=3,CF=1,N=2,taps=[0.5,-1.5]",
        "exact signed convolution, accepted history, ready/valid, reset and stalls",
    ),
    "std.peripheral.regbus::module:BasicPeripheralTarget32": (
        "peripheral-target", "RegRequest<32,32>,RegResponse<32>",
        "one accepted request produces one captured response, with error data cleared and stall hold",
    ),
    "std.peripheral.pwm::module:Pwm16": (
        "pwm", "PERIOD=4,DUTY=2",
        "phase recurrence on reset/disable/wrap and output duty gating",
    ),
    "std.coding.crc::module:RvCrc32Byte": (
        "crc32", "CRC-32/ISO-HDLC, CrcByteBeat",
        "byte order, checksum, frame restart, reset and output correspondence under arbitrary stalls",
    ),
    "std.coding.secded::function:secded_encode": (
        "secded", "K=4,Q=3,R=3,H=7",
        "all payloads match the independent extended-Hamming layout and parity equations",
    ),
    "std.coding.secded::function:secded_decode": (
        "secded", "K=4,Q=3,R=3,H=7",
        "clean round-trip, every single-bit correction and every distinct double-bit detection",
    ),
    "std.stream.core::module:RvFifo": (
        "fifo", "T=u3,D=2",
        "shift-queue correspondence for order, payload, capacity, reset and replacement under stalls",
    ),
    "std.storage.core::module:StorageDualPortMemory": (
        "dual-port-memory", "T=u3,N=2,AW=1",
        "read-first and disabled-read hold on both ports, A-priority writes, "
        "and synchronous reset of storage and read results",
    ),
    "std.soc.memory::module:SocSram32": (
        "soc-sram", "WORDS=2,RegBus<32,32>",
        "byte mask, alignment and range rejection, reset-preserved writes, "
        "and read snapshots under response backpressure",
    ),
}
ADDITIONAL_EVIDENCE = {
    "std.stream.core::module:RvFifo": {
        "status": "partial",
        "proof_level": "bounded-pass:6",
        "case": "tests/integration/test_stdlib_stream_z3.py::"
        "test_bounded_fifo_ready_valid_and_mutation[stream_core-queue]",
        "contract": "ready/valid output stability for T=FrameBeat<u8,u2>,D=4",
        "specialization": "T=FrameBeat<u8,u2>,D=4",
        "mode": "bmc",
        "depth": "6",
        "assumptions": "initial reset and generated input ready/valid contract",
    },
}
COMPONENT_TEST = "tests/integration/test_stdlib_component_proofs.py"
for identity, (case, specialization, contract) in COMPONENT_PROOFS.items():
    EVIDENCE[identity] = {
        "status": "partial",
        "proof_level": "proven",
        "case": f"{COMPONENT_TEST}::test_stdlib_component_proof_and_mutation[{case}]",
        "contract": contract,
        "specialization": specialization,
        "mode": "prove",
        "depth": "8",
        "assumptions": "none (binary combinational inputs)" if case == "secded" else "initial synchronous reset edge",
    }


KNOWN_BLOCKERS = {
    "std.bus.axi4::module:AXI4ReadManager": (
        "blocked", "reduced 8x8 two-slot ready/valid Z3 BMC times out"
    ),
    "std.storage.core::module:StorageAsyncFifo": (
        "unsupported", "no end-to-end multi-domain CDC proof contract"
    ),
}


def _passing_case_properties(path: Path) -> dict[str, dict[str, str]]:
    """Read properties only from passing, uniquely identified test cases."""
    confirmed = {}
    for case in ElementTree.parse(path).getroot().iter("testcase"):
        if any(case.find(tag) is not None for tag in ("failure", "error", "skipped")):
            continue
        classname, name = case.get("classname"), case.get("name")
        if not classname or not name:
            continue
        identity = f"{classname.replace('.', '/')}.py::{name}"
        if identity in confirmed:
            raise ValueError(f"duplicate passing JUnit case: {identity}")
        confirmed[identity] = {
            key: value
            for prop in case.findall("./properties/property")
            if (key := prop.get("name")) is not None and (value := prop.get("value")) is not None
        }
    return confirmed


def confirmed_cases_from_junit(path: Path) -> dict[str, tuple[str, str]]:
    """Accept only passing cases that publish their exact stdlib source hash."""
    return {
        case: (properties["stdlib_source"], properties["stdlib_source_sha256"])
        for case, properties in _passing_case_properties(path).items()
        if properties.get("stdlib_source") and properties.get("stdlib_source_sha256")
    }


def component_receipts_from_junit(path: Path) -> dict[str, dict[str, str]]:
    return {
        case: {key.removeprefix("stdlib_"): value for key, value in props.items()
               if key.startswith("stdlib_")}
        for case, props in _passing_case_properties(path).items()
        if case.startswith(COMPONENT_TEST + "::")
    }


def component_compiler_sha256() -> str:
    """Identify the compiler sources, grammar/cache and bundled target data."""
    compiler = ROOT / "zlang"
    digest = hashlib.sha256()
    for path in sorted(compiler.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".lark", ".larkbin", ".json"}:
            digest.update(path.relative_to(compiler).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def component_recipe_sha256() -> str:
    digest = hashlib.sha256()
    for relative in (COMPONENT_TEST, "tests/support/stdlib_formal.py"):
        digest.update(hashlib.sha256((ROOT / relative).read_bytes()).digest())
    return digest.hexdigest()


def _component_receipt_matches(
    receipt: Mapping[str, str], *, source: str, source_hash: str,
) -> bool:
    if (
        receipt.get("source") != source
        or receipt.get("source_sha256") != source_hash
        or receipt.get("recipe_sha256") != component_recipe_sha256()
        or receipt.get("compiler_sha256") != component_compiler_sha256()
        or receipt.get("result") != "proven"
        or receipt.get("mutation_result") != "failed"
        or not re.fullmatch(r"selected:[a-f0-9]{64}", receipt.get("selected_ir", ""))
        or any(not re.fullmatch(r"[a-f0-9]{64}", receipt.get(key, ""))
               for key in ("rtl_sha256", "harness_sha256", "proof_input_sha256"))
    ):
        return False
    try:
        dependencies = json.loads(receipt["dependencies"])
        versions = json.loads(receipt["tool_versions"])
    except (KeyError, ValueError):
        return False
    if not isinstance(dependencies, dict) or not isinstance(versions, dict) or not versions:
        return False
    known_sources = {
        "std." + ".".join(path.relative_to(STDLIB).with_suffix("").parts): path
        for path in STDLIB.rglob("*.zhl")
    }
    unit = "std." + ".".join(Path(source).relative_to("stdlib").with_suffix("").parts)
    return dependencies.get(unit) == source_hash and all(
        name in known_sources
        and hashlib.sha256(known_sources[name].read_bytes()).hexdigest() == digest
        for name, digest in dependencies.items()
    )


def _attach_evidence(
    entry: dict[str, object],
    confirmed_cases: Mapping[str, tuple[str, str]],
    component_receipts: Mapping[str, Mapping[str, str]],
) -> None:
    key = str(entry["identity"])
    evidence = EVIDENCE.get(key)
    if not evidence:
        return
    entry.update(evidence)
    case = evidence["case"]
    source = str(entry["source"])
    source_hash = str(entry["source_sha256"])
    confirmed = confirmed_cases.get(case) == (source, source_hash)
    if key in COMPONENT_PROOFS:
        receipt = component_receipts.get(case, {})
        confirmed = confirmed and _component_receipt_matches(receipt, source=source, source_hash=source_hash)
        if confirmed:
            entry["receipt"] = dict(receipt)
    extra = ADDITIONAL_EVIDENCE.get(key)
    if extra:
        retained = dict(extra)
        if confirmed_cases.get(extra["case"]) != (source, source_hash):
            retained["status"] = "evidence-unchecked"
            retained.pop("proof_level", None)
        entry["additional_evidence"] = [retained]
    if not confirmed:
        entry["status"] = "evidence-unchecked"
        entry.pop("proof_level", None)


def catalog(
    confirmed_cases: Mapping[str, tuple[str, str]] | None = None,
    component_receipts: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, object]:
    confirmed_cases = confirmed_cases or {}
    component_receipts = component_receipts or {}
    entries: list[dict[str, object]] = []
    for source in sorted(STDLIB.rglob("*.zhl")):
        unit = "std." + ".".join(source.relative_to(STDLIB).with_suffix("").parts)
        source_bytes = source.read_bytes()
        syntax = parse(source_bytes.decode("utf-8"))
        source_hash = hashlib.sha256(source_bytes).hexdigest()
        declarative = source.relative_to(STDLIB).parts[0] in {"arch", "target"}
        for module in (*syntax.submodules, syntax):
            key = f"{unit}::module:{module.name}"
            entry = {
                "identity": key,
                "source": str(source.relative_to(ROOT)),
                "source_sha256": source_hash,
            }
            if declarative:
                if any((
                    module.assignments, module.registers, module.instances,
                    module.rules, module.fifos, module.memories,
                )):
                    raise ValueError(f"executable module classified static-only: {key}")
                entry["status"] = "static-only"
            else:
                entry["status"] = "unverified"
            if key in KNOWN_BLOCKERS:
                entry["status"], entry["blocker"] = KNOWN_BLOCKERS[key]
            entry["proof_owner"] = "stdlib/" + source.relative_to(STDLIB).parts[0].removesuffix(".zhl")
            if entry["status"] == "static-only":
                entry["disposition"] = "declaration-validation"
            elif key in EVIDENCE:
                entry["disposition"] = "formal-contract"
            else:
                entry["disposition"] = "open-proof-gap"
                entry["proof_gap"] = entry.get("blocker", "No admitted executable proof recipe")
            _attach_evidence(entry, confirmed_cases, component_receipts)
            entries.append(entry)
        for function in syntax.functions:
            key = f"{unit}::function:{function.name}"
            entry = {
                "identity": key,
                "source": str(source.relative_to(ROOT)),
                "source_sha256": source_hash,
                "status": "unverified",
            }
            _attach_evidence(entry, confirmed_cases, component_receipts)
            entries.append(entry)
        static_declarations = (
            ("struct", syntax.structs),
            ("enum", syntax.enums),
            ("protocol", syntax.protocols),
            ("type-alias", syntax.type_aliases),
            ("architecture", syntax.architecture_templates),
            ("resource", syntax.resource_definitions),
            ("target-family", syntax.target_families),
            ("target-instance", syntax.target_instances),
        )
        for kind, declarations in static_declarations:
            for declaration in declarations:
                entries.append({
                    "identity": f"{unit}::{kind}:{declaration.name}",
                    "source": str(source.relative_to(ROOT)),
                    "source_sha256": source_hash,
                    "status": "static-only",
                })
    entries.sort(key=lambda item: item["identity"])
    keys = {entry["identity"] for entry in entries}
    if len(keys) != len(entries):
        raise ValueError("stdlib formal inventory contains duplicate identities")
    stale = sorted((EVIDENCE.keys() | ADDITIONAL_EVIDENCE.keys()) - keys)
    if stale:
        raise ValueError("formal evidence names missing stdlib declarations: " + ", ".join(stale))
    stale_blockers = sorted(KNOWN_BLOCKERS.keys() - keys)
    if stale_blockers:
        raise ValueError(
            "formal blockers name missing stdlib declarations: "
            + ", ".join(stale_blockers)
        )
    context = FormalToolchainContext.discover()
    return {
        "schema": 1,
        "compiler_version": __version__,
        "tool_versions": dict(context.versions),
        "missing_tools": list(context.missing),
        "entries": entries,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--junit", type=Path,
                        help="JUnit report from this exact checkout's formal run")
    args = parser.parse_args()
    confirmed = (
        confirmed_cases_from_junit(args.junit)
        if args.junit is not None else {}
    )
    receipts = component_receipts_from_junit(args.junit) if args.junit is not None else {}
    report = catalog(confirmed, receipts)
    if args.junit is not None:
        missing = sorted(
            evidence["case"] for item in report["entries"]
            for evidence in (item, *item.get("additional_evidence", ()))
            if evidence["status"] == "evidence-unchecked"
        )
        if missing:
            parser.error("formal evidence cases did not pass: " + ", ".join(missing))
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

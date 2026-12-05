"""Bounded native-versus-generated-RTL simulation comparison.

The native simulator remains the public execution engine.  This module emits
the same compiler-owned direct-SystemVerilog artifact for either supported
external simulator, drives its physical top ABI with a shared testbench, and
compares every physical output after every requested event.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Iterator, Literal

from zlang.backend.companions import publish_companion_bundle
from zlang.backend.systemverilog import emit_artifact
from zlang.ir.interfaces import InterfaceProtocol, request_response_field_name
from zlang.ir.module import Module, PortDirection
from zlang.ir.top_abi import TopPhysicalABI
from zlang.sim import Program, SimulationRuntimeError, Simulator, _pack_value
from zlang.common.subprocess import run_bounded_process, subprocess_text
from zlang.common.files import file_digest
from zlang.simulation_comparison_testbench import (
    DEFAULT_TESTBENCH_MODULE, STIMULUS_FILE, render_testbench,
)


SIMULATION_COMPARISON_SCHEMA = "zlang-simulation-comparison-v1"
ExternalSimulator = Literal["iverilog", "verilator"]


class SimulationComparisonError(SimulationRuntimeError):
    """Generated RTL could not be proven equal to the native event trace."""


@dataclass(frozen=True)
class SimulationComparison:
    """One successful comparison and the native public results it validated."""

    simulator: ExternalSimulator
    plan_identity: str
    artifact_hash: str
    native_outputs: tuple[dict[str, object], ...]
    native_trace: tuple[dict[str, int], ...]
    rtl_trace: tuple[dict[str, int], ...]
    artifact_directory: Path | None = None


def _public_port_paths(
    module: Module, abi: TopPhysicalABI,
) -> dict[str, tuple[str, ...]]:
    paths = {port.name: (port.name,) for port in module.ports}
    for aggregate in module.aggregate_protocol_endpoints:
        for member in aggregate.members:
            physical = f"{aggregate.name}__{member.name}"
            if physical not in paths:
                raise SimulationComparisonError(
                    f"aggregate member '{physical}' has no compiler-owned port"
                )
            paths[physical] = (aggregate.name, member.name)
    public_paths = {
        leaf.member_path[:2 if leaf.category == "aggregate" else 1]
        for leaf in abi.leaves
        if leaf.category in {"port", "aggregate"}
    }
    return {name: path for name, path in paths.items() if path in public_paths}


def _nested_value(value: object, path: Sequence[str], *, name: str) -> object:
    current = value
    for segment in path:
        if not isinstance(current, Mapping) or segment not in current:
            raise SimulationComparisonError(
                f"simulation input '{name}' has no field '{segment}'"
            )
        current = current[segment]
    return current


def _physical_leaf_value(leaf, packed: int) -> int:
    """Gather the compiler-owned ABI layout, including strided struct arrays."""

    if leaf.packed_lsb is not None:
        return (packed >> leaf.packed_lsb) & ((1 << leaf.width) - 1)
    slices = sorted(leaf.packed_element_slices, key=lambda item: item.indices)
    if not slices or sum(item.msb - item.lsb + 1 for item in slices) != leaf.width:
        raise SimulationComparisonError(f"incomplete physical layout for '{leaf.external_name}'")
    result, offset = 0, 0
    for item in slices:
        width = item.msb - item.lsb + 1
        result |= ((packed >> item.lsb) & ((1 << width) - 1)) << offset
        offset += width
    return result


def _packed_events(
    module: Module,
    events: Sequence[Mapping[str, object]],
) -> tuple[dict[str, object], ...]:
    """Project public semantic event updates onto exact physical ABI leaves."""

    abi = module.top_physical_abi
    paths = _public_port_paths(module, abi)
    request_responses = {item.name for item in module.request_responses}
    inputs = tuple(
        leaf
        for leaf in abi.inputs
        if leaf.category not in {"clock", "reset"}
    )
    result: list[dict[str, object]] = []
    for event in events:
        updates: dict[str, int] = {}
        raw_updates = event.get("set", {})
        if not isinstance(raw_updates, Mapping):
            raise SimulationComparisonError("event set field must be a mapping")
        for raw_name, value in raw_updates.items():
            name = str(raw_name)
            if name in paths:
                prefix = paths[name]
            elif name in request_responses:
                prefix = (name,)
            else:
                raise SimulationComparisonError(
                    f"unknown public simulation input '{name}'"
                )
            selected = tuple(
                leaf
                for leaf in inputs
                if leaf.member_path[: len(prefix)] == prefix
            )
            if not selected:
                raise SimulationComparisonError(
                    f"public simulation input '{name}' has no physical input leaves"
                )
            roots: dict[str, list[object]] = {}
            for leaf in selected:
                root = leaf.packed_root_external_name
                if root is None or leaf.packed_root_type is None:
                    raise SimulationComparisonError(
                        f"physical input '{leaf.external_name}' has no packed root"
                    )
                roots.setdefault(root, []).append(leaf)
            for root, leaves in roots.items():
                first = leaves[0]
                relative = first.member_path[len(prefix) :]
                if first.category in {"port", "aggregate"}:
                    relative = () if first.signal_kind == "wire" else (first.signal_kind,)
                elif first.category == "request_response":
                    relative = tuple(first.member_path[1:3])
                packed = _pack_value(
                    first.packed_root_type,
                    _nested_value(value, relative, name=name) if relative else value,
                )
                for leaf in leaves:
                    updates[leaf.external_name] = _physical_leaf_value(leaf, packed)
        resets = event.get("reset", {})
        edges = event.get("edges", ())
        if not isinstance(resets, Mapping):
            raise SimulationComparisonError("event reset field must be a mapping")
        if not isinstance(edges, Sequence) or isinstance(edges, (str, bytes)):
            raise SimulationComparisonError("event edges field must be a sequence")
        result.append(
            {
                "set": updates,
                "reset": {str(name): value for name, value in resets.items()},
                "edges": tuple(str(name) for name in edges),
            }
        )
    return tuple(result)


def _physical_output_sample(instance: Simulator) -> dict[str, int]:
    module = instance.program.module
    abi = module.top_physical_abi
    paths = _public_port_paths(module, abi)
    ports = {port.name: port for port in module.ports}
    result: dict[str, int] = {}
    packed_roots: dict[str, int] = {}
    for leaf in abi.outputs:
        if leaf.packed_root_type is None:
            raise SimulationComparisonError(
                f"physical output '{leaf.external_name}' has no packed type"
            )
        if leaf.category == "request_response":
            owner, channel, signal = leaf.member_path[:3]
            internal = request_response_field_name(owner, channel, signal)
        else:
            matches = (
                (name, path)
                for name, path in paths.items()
                if leaf.member_path[: len(path)] == path
            )
            try:
                root_name, _ = max(matches, key=lambda item: len(item[1]))
            except ValueError as error:
                raise SimulationComparisonError(
                    f"physical output '{leaf.external_name}' has no public owner"
                ) from error
            port = ports[root_name]
            # Native roots already have the exact packed ABI value. Public
            # get() deliberately leaves unions packed, so do not repack its
            # result as a TaggedUnionValue or guess an active variant.
            if port.protocol is InterfaceProtocol.WIRE:
                internal = root_name
            else:
                internal = instance._protocols.field_name(port, leaf.signal_kind)
        if internal not in packed_roots:
            packed_roots[internal] = instance.get_packed(internal)
        result[leaf.external_name] = _physical_leaf_value(leaf, packed_roots[internal])
    return result


def _native_trace(
    program: Program,
    events: Sequence[Mapping[str, object]],
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, int], ...]]:
    outputs: list[dict[str, object]] = []
    trace: list[dict[str, int]] = []
    with program.create() as instance:
        for event in events:
            outputs.append(instance.run_events((event,))[0])
            trace.append(_physical_output_sample(instance))
    return tuple(outputs), tuple(trace)




def _run_bounded(
    command: Sequence[str],
    *,
    directory: Path,
    timeout: float,
    phase: Literal["compile", "run"],
) -> subprocess.CompletedProcess[str]:
    try:
        completed = run_bounded_process(
            tuple(command), cwd=directory, capture_output=True, text=True,
            env={**os.environ, "CCACHE_DISABLE": "1"}, timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        stdout, stderr = subprocess_text(error.stdout), subprocess_text(error.stderr)
        (directory / f"{phase}.log").write_text(
            f"timeout after {timeout:g} seconds\nstdout:\n{stdout}\nstderr:\n{stderr}",
            encoding="utf-8",
        )
        raise SimulationComparisonError(
            f"external simulation {phase} command exceeded {timeout:g} seconds: "
            + " ".join(command)
            + f"\npartial stdout:\n{stdout[-4096:]}\npartial stderr:\n{stderr[-4096:]}"
        ) from error
    stdout, stderr = completed.stdout, completed.stderr
    (directory / f"{phase}.log").write_text(
        "stdout:\n" + stdout + "\nstderr:\n" + stderr,
        encoding="utf-8",
    )
    return completed


def _tool_commands(
    simulator: ExternalSimulator,
    *,
    directory: Path,
    testbench_module: str = DEFAULT_TESTBENCH_MODULE,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    build = directory / "build"
    build.mkdir(parents=True, exist_ok=True)
    if simulator == "iverilog":
        compiler = shutil.which("iverilog")
        runtime = shutil.which("vvp")
        if compiler is None or runtime is None:
            raise SimulationComparisonError(
                "Icarus comparison requires both 'iverilog' and 'vvp' on PATH"
            )
        return (
            (
                compiler,
                "-g2012",
                "-s",
                testbench_module,
                "-o",
                "build/compare_sim.vvp",
                "design.sv",
                "compare_tb.sv",
            ),
            (runtime, "build/compare_sim.vvp"),
        )
    if simulator == "verilator":
        compiler = shutil.which("verilator")
        if compiler is None:
            raise SimulationComparisonError(
                "Verilator comparison requires 'verilator' on PATH"
            )
        return (
            (
                compiler,
                "--binary",
                "--timing",
                "--top-module",
                testbench_module,
                "--Mdir",
                "build/obj",
                "-o",
                "compare_sim",
                "-Wno-DECLFILENAME",
                "-Wno-TIMESCALEMOD",
                "-Wno-UNUSED",
                "-Wno-UNDRIVEN",
                "design.sv",
                "compare_tb.sv",
            ),
            (str(directory / "build" / "obj" / "compare_sim"),),
        )
    raise SimulationComparisonError(
        f"unsupported RTL simulator '{simulator}'; expected iverilog or verilator"
    )


def _parse_trace(
    stdout: str,
    *,
    event_count: int,
    output_names: Sequence[str],
) -> tuple[dict[str, int], ...]:
    trace = [dict() for _ in range(event_count)]
    expected_names = set(output_names)
    for line in stdout.splitlines():
        if not line.startswith("sample "):
            continue
        fields = line.split()
        if len(fields) != 4:
            raise SimulationComparisonError(f"malformed RTL sample line: {line!r}")
        _, raw_index, name, value = fields
        try:
            index = int(raw_index)
        except ValueError as error:
            raise SimulationComparisonError(f"malformed RTL sample line: {line!r}") from error
        if index < 0 or index >= event_count or name not in expected_names:
            raise SimulationComparisonError(f"unexpected RTL sample line: {line!r}")
        if name in trace[index]:
            raise SimulationComparisonError(
                f"duplicate RTL sample for event {index}, output '{name}'"
            )
        if any(character in value.lower() for character in ("x", "z")):
            raise SimulationComparisonError(
                f"RTL output '{name}' is unknown/high-impedance at event {index}"
            )
        try:
            trace[index][name] = int(value, 16)
        except ValueError as error:
            raise SimulationComparisonError(f"malformed RTL sample line: {line!r}") from error
    for index, sample in enumerate(trace):
        missing = expected_names - set(sample)
        if missing:
            raise SimulationComparisonError(
                f"RTL trace is missing output '{sorted(missing)[0]}' at event {index}"
            )
    return tuple(trace)


def _assert_equal(
    native: Sequence[dict[str, int]],
    rtl: Sequence[dict[str, int]],
    *,
    simulator: str,
    plan_identity: str,
) -> None:
    if len(native) != len(rtl):
        raise SimulationComparisonError(
            f"simulation trace length mismatch for plan {plan_identity}: "
            f"native={len(native)}, {simulator}={len(rtl)}"
        )
    for index, (left, right) in enumerate(zip(native, rtl, strict=True)):
        if left != right:
            names = sorted(set(left) | set(right))
            name = next(item for item in names if left.get(item) != right.get(item))
            raise SimulationComparisonError(
                f"simulation mismatch for plan {plan_identity} at event {index}, "
                f"output '{name}': native={left.get(name)!r}, "
                f"{simulator}={right.get(name)!r}"
            )


@contextmanager
def _comparison_directory(path: Path | None) -> Iterator[tuple[Path, bool]]:
    if path is None:
        with tempfile.TemporaryDirectory(prefix="zlang-sim-compare-") as raw:
            yield Path(raw), False
        return
    destination = Path(path)
    if destination.is_symlink():
        raise SimulationComparisonError(
            f"comparison artifact directory '{destination}' must not be a symlink"
        )
    # Commands execute with this directory as cwd. Keep executable/artifact
    # paths absolute rather than resolving a relative prefix twice. Check the
    # caller's final component for symlinks before canonicalizing it.
    destination = destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        raise SimulationComparisonError(
            f"comparison artifact directory '{destination}' must be empty"
        )
    destination.mkdir(parents=True, exist_ok=True)
    yield destination, True


def _positive_timeout(value: object, *, name: str) -> float:
    try:
        seconds = (
            float(value) if isinstance(value, (int, float)) and not isinstance(value, bool)
            else 0.0
        )
    except OverflowError:
        seconds = 0.0
    if not math.isfinite(seconds) or seconds <= 0:
        raise SimulationComparisonError(f"{name} must be a finite positive number")
    return seconds


def compare_program(
    program: Program,
    events: Sequence[Mapping[str, object]],
    *,
    simulator: ExternalSimulator,
    artifact_directory: Path | None = None,
    timeout: float = 120,
    build_timeout: float | None = None,
) -> SimulationComparison:
    """Compare native and Direct-SV traces with bounded external commands.

    ``timeout`` bounds execution.  An explicit ``build_timeout`` independently
    bounds RTL/C++ compilation; omission preserves the historical per-command
    timeout used by the CLI and existing API callers.
    """

    timeout = _positive_timeout(timeout, name="comparison timeout")
    build_timeout = (
        timeout
        if build_timeout is None
        else _positive_timeout(build_timeout, name="comparison build timeout")
    )
    normalized_events = tuple(events)
    native_outputs, native_trace = _native_trace(program, normalized_events)
    packed_events = _packed_events(program.module, normalized_events)
    if program.physical_graph is not None:
        from zlang.backend.systemverilog import emit_target_artifact

        artifact = emit_target_artifact(
            program.module,
            program.physical_graph,
            selected_ir_identity=str(program.plan.payload["canonical_ir_identity"]),
            external_mappings=program.physical_mappings,
        )
    else:
        artifact = emit_artifact(
            program.module,
            selected_ir_identity=str(program.plan.payload["canonical_ir_identity"]),
            external_mappings=program.physical_mappings,
        )
    with _comparison_directory(artifact_directory) as (directory, retained):
        design_path = directory / "design.sv"
        testbench_path = directory / "compare_tb.sv"
        stimulus_path = directory / STIMULUS_FILE
        try:
            testbench = render_testbench(
                program.module,
                artifact.module,
                packed_events,
                rtl_text=artifact.text,
            )
        except ValueError as error:
            raise SimulationComparisonError(str(error)) from error
        if STIMULUS_FILE in {item.logical_path for item in artifact.companions}:
            raise SimulationComparisonError('comparison stimulus conflicts with RTL companion')
        design_path.write_text(artifact.text, encoding="utf-8")
        testbench_path.write_text(testbench.text, encoding="utf-8")
        stimulus_path.write_text(testbench.stimulus, encoding="utf-8")
        publish_companion_bundle(artifact.companions, directory)
        compile_command, run_command = _tool_commands(
            simulator, directory=directory, testbench_module=testbench.module_name,
        )
        compiled = _run_bounded(
            compile_command, directory=directory, timeout=build_timeout, phase="compile",
        )
        if compiled.returncode != 0:
            shutil.rmtree(directory / "build", ignore_errors=True)
            raise SimulationComparisonError(
                f"{simulator} failed to compile generated RTL: "
                + (compiled.stderr.strip() or compiled.stdout.strip())
            )
        executed = _run_bounded(
            run_command, directory=directory, timeout=timeout, phase="run",
        )
        if executed.returncode != 0:
            shutil.rmtree(directory / "build", ignore_errors=True)
            raise SimulationComparisonError(
                f"{simulator} failed while executing generated RTL: "
                + (executed.stderr.strip() or executed.stdout.strip())
            )
        output_names = tuple(
            leaf.external_name
            for leaf in program.module.top_physical_abi.leaves
            if leaf.direction is PortDirection.OUTPUT
        )
        rtl_trace = _parse_trace(
            executed.stdout,
            event_count=len(normalized_events),
            output_names=output_names,
        )
        _assert_equal(
            native_trace,
            rtl_trace,
            simulator=simulator,
            plan_identity=program.plan.identity,
        )
        shutil.rmtree(directory / "build", ignore_errors=True)
        manifest = {
            "schema": SIMULATION_COMPARISON_SCHEMA,
            "simulator": simulator,
            "plan_identity": program.plan.identity,
            "artifact_hash": artifact.artifact_hash,
            "event_count": len(normalized_events),
            "native_trace": native_trace,
            "rtl_trace": rtl_trace,
            "files": {
                "design.sv": file_digest(design_path),
                "compare_tb.sv": file_digest(testbench_path),
                STIMULUS_FILE: file_digest(stimulus_path),
                **{
                    companion.logical_path: companion.file_hash
                    for companion in artifact.companions
                },
            },
        }
        (directory / "comparison.json").write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        return SimulationComparison(
            simulator=simulator,
            plan_identity=program.plan.identity,
            artifact_hash=artifact.artifact_hash,
            native_outputs=native_outputs,
            native_trace=native_trace,
            rtl_trace=rtl_trace,
            artifact_directory=directory if retained else None,
        )


__all__ = [
    "ExternalSimulator",
    "SIMULATION_COMPARISON_SCHEMA",
    "SimulationComparison",
    "SimulationComparisonError",
    "compare_program",
]

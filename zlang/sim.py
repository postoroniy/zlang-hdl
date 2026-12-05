"""Public persistent native simulation API.

Generated RTL comparison is an explicit validation mode; it is never an
execution fallback for an unsupported native plan.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
import threading
from zlang.compilation_inputs import PhysicalCompilationInputs
from zlang.incremental_workspace import IncrementalWorkspaceSession
from zlang.source_identity import validate_source_path
from zlang.persistent_simulation_plan import load_or_build as _load_simulation_plan
from zlang.ir import csr as ir_csr
from zlang.ir.interfaces import InterfaceProtocol
from zlang.ir.module import Module, PortDirection
from zlang.ir.cdc import ClockDomain
from zlang.ir.types import HardwareType
from zlang.opt.identity import canonical_ir_identity
from zlang.simulation_event_runner import SimulationEventRunner
from zlang.simulation_initial_state import resolve_initial_registers
from zlang.simulation_logic import LogicBit, LogicVector
from zlang.simulation_protocol_access import SimulationProtocolAccess
from zlang.simulation_primitives import (
    int_from_limbs as _limbs_to_int,
    int_to_limbs as _int_to_limbs,
)
from zlang.simulation_errors import (
    ProtocolViolation,
    VerificationAssertionError,
    VerificationCoverWitness,
    VerificationRequirementViolation,
)
from zlang.simulation_plan import (
    JitUnsupportedFeatureError,
    SIMULATION_RUNTIME_ABI,
    SimulationPlan,
    SimulationPlanError,
)
from zlang.simulation_values import (
    SimulationRuntimeError,
    pack_value as _pack_value,
    unpack_value as _unpack_value,
)


@dataclass(frozen=True)
class SimulationInstrumentationEvent:
    """One source-restored generic event emitted by the primitive machine."""

    event_id: int
    category: str
    event_index: int
    clock: str
    hierarchy_path: tuple[str, ...]
    scope_id: str
    scope_name: str
    clause_id: str
    clause_name: str


_PROGRAM_CACHE_ENTRIES = 8
_PROGRAM_CACHE: OrderedDict[str, object] = OrderedDict()
_PROGRAM_CACHE_LOCK = threading.RLock()
_COMPILATION_WORKSPACE = IncrementalWorkspaceSession()


def _logic_vector_from_native(
    raw: tuple[list[int], list[int], int],
) -> LogicVector:
    value, unknown, width = raw
    return LogicVector(
        int(width),
        _limbs_to_int(value),
        _limbs_to_int(unknown),
    )


def _native_runtime():
    try:
        import _zlang_native_sim
    except ImportError as error:
        raise JitUnsupportedFeatureError(
            "the compatible ZLang native simulation runtime is not installed; "
            "install 'zlang-hdl[native]' for a supported platform"
        ) from error
    actual_abi = _zlang_native_sim.runtime_abi()
    if actual_abi != SIMULATION_RUNTIME_ABI:
        raise JitUnsupportedFeatureError(
            "the installed native simulation runtime ABI is incompatible: "
            f"expected {SIMULATION_RUNTIME_ABI!r}, found {actual_abi!r}"
        )
    return _zlang_native_sim


def _compiled_native_program(plan: SimulationPlan) -> object:
    """Reuse exact executable code across native simulation entry points.

    Source provenance remains owned by each caller's current plan/module.
    Check runtime availability and ABI even on a cache hit; failed compiles
    never enter the existing bounded LRU.
    """

    runtime = _native_runtime()
    cache_key = f"native:{plan.execution_identity}"
    with _PROGRAM_CACHE_LOCK:
        native = _PROGRAM_CACHE.get(cache_key)
        if native is None:
            native = runtime.compile_plan_bytes(plan.to_bytes())
            _PROGRAM_CACHE[cache_key] = native
            while len(_PROGRAM_CACHE) > _PROGRAM_CACHE_ENTRIES:
                _PROGRAM_CACHE.popitem(last=False)
        else:
            _PROGRAM_CACHE.move_to_end(cache_key)
        return native


def write_fst_trace(
    path: Path,
    module: str,
    widths: Mapping[str, int],
    deltas: Iterable[tuple[int, Mapping[str, tuple[int, str]]]],
) -> None:
    """Write one compiler-owned native trace through the Rust FST owner."""

    try:
        _native_runtime().write_fst_trace(
            Path(path),
            module,
            dict(widths),
            [(timestamp, dict(changes)) for timestamp, changes in deltas],
        )
    except (ValueError, RuntimeError) as error:
        raise SimulationRuntimeError(str(error)) from error


@dataclass(frozen=True)
class Program:
    """One compiled immutable simulation program, reusable across instances."""

    # Failure formatting must not recursively expand retained hardware graphs.
    plan: SimulationPlan = field(repr=False)
    module: Module = field(repr=False)
    _native: object = field(repr=False)
    selected_ir_identity: str | None = None
    strict_uninitialized: bool = False
    logic_state: bool = False
    physical_inputs: PhysicalCompilationInputs | None = field(
        default=None, repr=False, compare=False,
    )
    simulation_blocks: tuple = field(default=(), repr=False, compare=False)
    simulation_locals: tuple = field(default=(), repr=False, compare=False)
    physical_graph: object | None = field(default=None, repr=False, compare=False)
    physical_mappings: tuple = field(default=(), repr=False, compare=False)

    @property
    def identity(self) -> str:
        return self.plan.identity

    def create(
        self,
        *,
        initial_registers: Mapping[str, str | LogicVector] | None = None,
        simulation: str | None = None,
        io_inputs: Mapping[str, Path | str] | None = None,
        io_outputs: Mapping[str, Path | str] | None = None,
    ) -> "Simulator":
        if simulation is not None:
            from zlang.simulation_io_runtime import create_io_instance
            return create_io_instance(self, simulation, io_inputs or {}, io_outputs or {}, initial_registers)
        if io_inputs or io_outputs:
            raise SimulationRuntimeError("I/O channel bindings require an active simulation block")
        if initial_registers and not self.logic_state:
            raise SimulationRuntimeError(
                "initial_registers requires logic_state=True so U/X provenance "
                "cannot be discarded"
            )
        if initial_registers and self.selected_ir_identity is None:
            raise SimulationRuntimeError(
                "initial_registers requires compiler-owned selected IR identity"
            )
        overrides = resolve_initial_registers(
            self.module,
            self.selected_ir_identity or "",
            initial_registers,
        )
        native = self._native.create(self.logic_state)
        if overrides:
            try:
                native.write_logic_state_batch(
                    [
                        (
                            "register",
                            name,
                            None,
                            _int_to_limbs(value.value, value.width),
                            _int_to_limbs(value.unknown, value.width),
                            value.width,
                        )
                        for name, value in overrides.items()
                    ]
                )
            except (ValueError, RuntimeError) as error:
                raise SimulationRuntimeError(str(error)) from error
        return Simulator(self, native)


class Simulator:
    """A mutable native instance; distinct instances may execute in parallel."""

    def __init__(
        self,
        program: Program,
        native: object,
    ) -> None:
        self.program = program
        self._native = native
        self._closed = False
        self._io = None
        hidden_csr_ports = {
            name
            for block in program.module.csr_blocks
            for name in (
                *(
                    item
                    for binding in block.state_bindings
                    for item in (
                        ir_csr.csr_state_port_name(binding),
                        ir_csr.csr_write_hit_port_name(binding),
                        ir_csr.csr_write_value_port_name(binding),
                    )
                ),
                *(
                    item
                    for binding in block.access_observations
                    for item in (
                        ir_csr.csr_read_hit_port_name(binding),
                        ir_csr.csr_observation_write_hit_port_name(binding),
                        ir_csr.csr_observation_write_value_port_name(binding),
                        ir_csr.csr_observation_value_port_name(binding),
                    )
                ),
                *(
                    ir_csr.csr_event_port_name(binding)
                    for register in block.registers for binding in register.events
                ),
                *(
                    ir_csr.csr_split_port_name(block, view)
                    for view in block.split_views
                ),
            )
        }
        self._hidden_csr_ports = frozenset(hidden_csr_ports)
        self._ports = {
            port.name: port
            for port in program.module.ports
            if port.name not in hidden_csr_ports
        }
        self._request_responses = {
            interface.name: interface
            for interface in program.module.request_responses
        }
        self._registers = {
            register.name: register for register in program.module.registers
        }
        self._trace_names: dict[str, str] = {}
        self._event_metadata = {
            int(item["id"]): item["metadata"]
            for item in program.plan.payload["events"]
        }
        self._verification_scopes: dict[tuple[tuple[str, ...], str], object] = {}
        self._verification_clauses: dict[tuple[tuple[str, ...], str], object] = {}
        self._index_verification(program.module, (program.module.name,))
        self._instrumentation_events: list[SimulationInstrumentationEvent] = []
        self._requirement_violations: list[VerificationRequirementViolation] = []
        self._cover_witnesses: dict[
            tuple[tuple[str, ...], str], VerificationCoverWitness
        ] = {}
        self._protocols = SimulationProtocolAccess(self)

    def _index_verification(self, module: Module, path: tuple[str, ...]) -> None:
        for scope in module.verification_scopes:
            self._verification_scopes[(path, scope.semantic_id)] = scope
            for clause in (*scope.requirements, *scope.goals):
                self._verification_clauses[(path, clause.semantic_id)] = clause
        for elaborated, child in zip(
            module.elaborated_instances, module.children, strict=True
        ):
            self._index_verification(
                child, (*path, elaborated.instance.name)
            )

    def _consume_instrumentation(self) -> BaseException | None:
        try:
            raw_events = self._native.drain_events()
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error
        failure: BaseException | None = None
        for raw_id, raw_index, raw_clock in raw_events:
            event_id = int(raw_id)
            try:
                metadata = self._event_metadata[event_id]
            except KeyError as error:
                raise SimulationRuntimeError(
                    f"native simulator emitted unknown event {event_id}"
                ) from error
            path = tuple(str(item) for item in metadata["hierarchy_path"])
            event = SimulationInstrumentationEvent(
                event_id=event_id,
                category=str(metadata["category"]),
                event_index=int(raw_index),
                clock=str(raw_clock),
                hierarchy_path=path,
                scope_id=str(metadata["scope_id"]),
                scope_name=str(metadata["scope_name"]),
                clause_id=str(metadata["clause_id"]),
                clause_name=str(metadata["clause_name"]),
            )
            self._instrumentation_events.append(event)
            if event.category == "runtime_violation":
                if failure is None:
                    failure = ProtocolViolation(event.clause_name)
                continue
            scope_key = (path, event.scope_id)
            clause_key = (path, event.clause_id)
            scope = self._verification_scopes.get(scope_key)
            clause = self._verification_clauses.get(clause_key)
            if scope is None or clause is None:
                raise SimulationRuntimeError(
                    "simulation event cannot be restored to its compiler-owned "
                    "verification declaration"
                )
            if event.category == "requirement_violation":
                self._requirement_violations.append(
                    VerificationRequirementViolation(
                        scope_id=event.scope_id,
                        scope_name=event.scope_name,
                        requirement_id=event.clause_id,
                        requirement_name=event.clause_name,
                        cycle=event.event_index,
                        source_origin=clause.source_origin,
                    )
                )
            elif event.category == "cover_witness":
                self._cover_witnesses.setdefault(
                    (event.hierarchy_path, event.clause_id),
                    VerificationCoverWitness(
                        scope_id=event.scope_id,
                        scope_name=event.scope_name,
                        goal_id=event.clause_id,
                        goal_name=event.clause_name,
                        cycle=event.event_index,
                        source_origin=clause.source_origin,
                    ),
                )
            elif event.category == "assertion_failure" and failure is None:
                failure = VerificationAssertionError(scope, clause, event.event_index)
                failure.clock = event.clock
                failure.hierarchy_path = event.hierarchy_path
        return failure

    def _raise_instrumentation_failure(
        self, error: BaseException | None = None
    ) -> None:
        failure = self._consume_instrumentation()
        if failure is not None:
            if error is None:
                raise failure
            raise failure from error

    @property
    def requirement_violations(self) -> tuple[VerificationRequirementViolation, ...]:
        return tuple(self._requirement_violations)

    @property
    def cover_witnesses(self) -> tuple[VerificationCoverWitness, ...]:
        return tuple(self._cover_witnesses.values())

    def _get_scalar(self, name: str, type_: HardwareType) -> object:
        if self.program.logic_state:
            raw = self.get_logic(name)
            return _unpack_value(type_, self._require_binary(name, raw))
        try:
            raw = _limbs_to_int(self._native.get_limbs(name))
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error
        return _unpack_value(type_, raw)

    def _require_open(self) -> None:
        if self._closed:
            raise SimulationRuntimeError("simulation instance is closed")

    def _require_binary(self, name: str, value: LogicVector) -> int:
        try:
            return value.require_binary(name="value")
        except ValueError as error:
            if self.program.strict_uninitialized:
                raise SimulationRuntimeError(
                    f"strict-uninitialized simulation observed '{name}': {error}"
                ) from error
            raise SimulationRuntimeError(
                f"typed read of '{name}' requires a binary value; {error}; "
                "use get_logic()"
            ) from error

    def set(self, name: str, value: object) -> None:
        self._require_open()
        if self._io is not None:
            self._io.check_external(name, value)
        interface = self._request_responses.get(name)
        if interface is not None:
            self._protocols.set_request_response(interface, value)
            return
        try:
            port = self._ports[name]
        except KeyError as error:
            raise SimulationRuntimeError(f"unknown public port '{name}'") from error
        if port.protocol is not InterfaceProtocol.WIRE:
            self._protocols.set_port(port, value)
            return
        self.set_packed(name, _pack_value(port.type, value))

    def set_packed(self, name: str, value: int) -> None:
        if self._io is not None:
            self._io.check_external(name)
        self._require_open()
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SimulationRuntimeError(
                "packed simulation values must be unsigned integers"
            )
        try:
            port = self._ports[name]
        except KeyError as error:
            raise SimulationRuntimeError(f"unknown public port '{name}'") from error
        if port.protocol is not InterfaceProtocol.WIRE:
            raise SimulationRuntimeError(
                "set_packed requires a scalar wire port; use set() with a "
                "protocol field mapping"
            )
        if value.bit_length() > port.type.width:
            raise SimulationRuntimeError(
                f"value does not fit {port.type.width}-bit input '{name}'"
            )
        try:
            self._native.set_limbs(name, _int_to_limbs(value, port.type.width))
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error

    def get(self, name: str) -> object:
        self._require_open()
        interface = self._request_responses.get(name)
        if interface is not None:
            return self._protocols.get_request_response(interface)
        if name in self._ports:
            port = self._ports[name]
            if port.protocol is not InterfaceProtocol.WIRE:
                return self._protocols.get_port(port)
        raw = self.get_packed(name)
        if name in self._ports:
            return _unpack_value(self._ports[name].type, raw)
        if name in self._registers:
            return _unpack_value(self._registers[name].type, raw)
        raise SimulationRuntimeError(f"unknown signal '{name}'")

    def get_packed(self, name: str) -> int:
        self._require_open()
        port = self._ports.get(name)
        if port is not None and port.protocol is not InterfaceProtocol.WIRE:
            raise SimulationRuntimeError(
                "get_packed requires a scalar wire port; use get() for a "
                "protocol endpoint"
            )
        if self.program.logic_state:
            return self._require_binary(name, self.get_logic(name))
        try:
            return _limbs_to_int(self._native.get_limbs(name))
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error

    def eval(self) -> dict[str, object]:
        self._require_open()
        try:
            self._native.eval()
        except RuntimeError as error:
            raise SimulationRuntimeError(str(error)) from error
        return self._step_outputs()

    def _step_outputs(self) -> dict[str, object]:
        if self.program.logic_state and not self.program.strict_uninitialized:
            return self.outputs_logic()
        return self.outputs()

    def set_logic(self, name: str, value: str | LogicVector) -> None:
        """Set one scalar input with an exact 0/1/U/X packed value."""

        self._require_open()
        if self._io is not None:
            self._io.check_external(name)
        if not self.program.logic_state:
            raise SimulationRuntimeError("set_logic requires logic_state=True")
        port = self._ports.get(name)
        if port is None:
            raise SimulationRuntimeError(f"unknown public port '{name}'")
        if port.protocol is not InterfaceProtocol.WIRE:
            raise SimulationRuntimeError("set_logic currently requires a scalar wire input")
        try:
            parsed = value if isinstance(value, LogicVector) else LogicVector.parse(value, port.type.width)
        except ValueError as error:
            raise SimulationRuntimeError(str(error)) from error
        try:
            self._native.set_logic(
                name,
                _int_to_limbs(parsed.value, parsed.width),
                _int_to_limbs(parsed.unknown, parsed.width),
                parsed.width,
            )
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error

    def get_logic(self, name: str) -> LogicVector:
        """Read a scalar signal without collapsing U/X provenance."""

        self._require_open()
        if not self.program.logic_state:
            port = self._ports.get(name)
            register = self._registers.get(name)
            if port is None and register is None:
                raise SimulationRuntimeError(f"unknown signal '{name}'")
            width = port.type.width if port is not None else register.type.width
            return LogicVector.known(self.get_packed(name), width)
        try:
            return _logic_vector_from_native(self._native.get_logic(name))
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error

    def outputs_logic(self) -> dict[str, LogicVector]:
        return {
            port.name: self.get_logic(port.name)
            for port in self._ports.values()
            if port.direction is PortDirection.OUTPUT
            and port.protocol is InterfaceProtocol.WIRE
        }

    def outputs(self) -> dict[str, object]:
        outputs = {
            port.name: self.get(port.name)
            for port in self._ports.values()
            if port.direction is PortDirection.OUTPUT
            or port.protocol is not InterfaceProtocol.WIRE
        }
        outputs.update(
            (interface.name, self._protocols.get_request_response(interface))
            for interface in self.program.module.request_responses
        )
        return outputs

    def edge(self, clock: str) -> dict[str, object]:
        self._require_open()
        if self._io is not None:
            return self._io.edge((clock,), lambda: self._edge_without_io(clock))
        return self._edge_without_io(clock)

    def _edge_without_io(self, clock: str) -> dict[str, object]:
        try:
            self._native.edge(clock)
        except (ValueError, RuntimeError) as error:
            self._raise_instrumentation_failure(error)
            raise SimulationRuntimeError(str(error)) from error
        self._raise_instrumentation_failure()
        return self._step_outputs()

    def edge_many(self, clocks: Iterable[str]) -> dict[str, object]:
        self._require_open()
        selected = tuple(clocks)
        if len(selected) != len(set(selected)):
            raise SimulationRuntimeError("one event cannot contain a clock twice")
        if self._io is not None:
            return self._io.edge(selected, lambda: self._edges_without_io(selected))
        return self._edges_without_io(selected)

    def _edges_without_io(self, selected) -> dict[str, object]:
        try:
            self._native.edge_many(list(selected))
        except (ValueError, RuntimeError) as error:
            self._raise_instrumentation_failure(error)
            raise SimulationRuntimeError(str(error)) from error
        self._raise_instrumentation_failure()
        return self._step_outputs()

    def reset(self, name: str, *, asserted: bool) -> dict[str, object]:
        self._require_open()
        try:
            self._native.reset(name, asserted)
        except (ValueError, RuntimeError) as error:
            self._raise_instrumentation_failure(error)
            raise SimulationRuntimeError(str(error)) from error
        self._raise_instrumentation_failure()
        if self._io is not None:
            self._io.reset(name, asserted)
        return self._step_outputs()

    def tick(self, clock: str) -> dict[str, object]:
        return self.edge(clock)

    def run_cycles(self, clock: str, count: int) -> dict[str, object]:
        self._require_open()
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise SimulationRuntimeError("cycle count must be a non-negative integer")
        if self._io is not None:
            from zlang.simulation_io_runtime import MAX_IO_EVENTS
            if count > MAX_IO_EVENTS:
                raise SimulationRuntimeError("simulation I/O exceeds the expanded-event limit")
            for _ in range(count):
                if self._io.finished:
                    break
                self.edge(clock)
            return self._step_outputs()
        try:
            self._native.run_cycles(clock, count)
        except (ValueError, RuntimeError) as error:
            self._raise_instrumentation_failure(error)
            raise SimulationRuntimeError(str(error)) from error
        self._raise_instrumentation_failure()
        return self._step_outputs()

    def run_events(
        self, events: Iterable[Mapping[str, object]]
    ) -> list[dict[str, object]]:
        return SimulationEventRunner(self).run(events)

    def enable_trace(self, signals: Iterable[str] | None = None) -> None:
        self._require_open()
        self._trace_names = {}
        if signals is None:
            selected = None
            chosen = (*self._ports, *self._request_responses)
        else:
            requested = tuple(signals)
            chosen = requested
            selected_items: list[str] = []
            for name in requested:
                interface = self._request_responses.get(name)
                if interface is not None:
                    for internal, public in self._protocols.request_response_trace_names(
                        interface
                    ):
                        selected_items.append(internal)
                        self._trace_names[internal] = public
                    continue
                port = self._ports.get(name)
                if port is None or port.protocol is InterfaceProtocol.WIRE:
                    selected_items.append(name)
                    self._trace_names[name] = name
                    continue
                selected_items.extend(
                    self._protocols.field_name(port, field)
                    for field in self._protocols.trace_fields(port)
                )
            selected = selected_items
        for name in chosen:
            interface = self._request_responses.get(name)
            if interface is not None:
                for internal, public in self._protocols.request_response_trace_names(
                    interface
                ):
                    self._trace_names[internal] = public
                continue
            port = self._ports.get(name)
            if port is None or port.protocol is InterfaceProtocol.WIRE:
                self._trace_names.setdefault(name, name)
                continue
            for protocol_field in self._protocols.trace_fields(port):
                self._trace_names[
                    self._protocols.field_name(port, protocol_field)
                ] = (
                    f"{name}.{protocol_field}"
                )
        if selected is None and self._hidden_csr_ports:
            selected = list(self._trace_names)
        try:
            self._native.enable_trace(selected)
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error

    def drain_trace(self) -> list[dict[str, int]]:
        self._require_open()
        try:
            return [
                {
                    self._trace_names.get(name, name): _limbs_to_int(value)
                    for name, value in item.items()
                }
                for item in self._native.drain_trace()
            ]
        except RuntimeError as error:
            raise SimulationRuntimeError(str(error)) from error

    def drain_logic_trace(self) -> list[dict[str, object]]:
        self._require_open()
        if not self.program.logic_state:
            return self.drain_trace()
        try:
            return [
                {
                    self._trace_names.get(name, name): (
                        _limbs_to_int(value[0])
                        if name == "$event"
                        else _logic_vector_from_native(value)
                    )
                    for name, value in item.items()
                }
                for item in self._native.drain_logic_trace()
            ]
        except (ValueError, RuntimeError) as error:
            raise SimulationRuntimeError(str(error)) from error

    @property
    def trace_widths(self) -> dict[str, int]:
        """Return exact packed widths for the currently named trace surface."""

        raw = {
            str(item["name"]): int(item["width"])
            for group in ("ports", "registers")
            for item in self.program.plan.payload[group]
        }
        return {
            self._trace_names.get(name, name): width
            for name, width in raw.items()
        }

    def drain_events(self) -> tuple[SimulationInstrumentationEvent, ...]:
        """Return and clear source-restored instrumentation events."""

        self._require_open()
        self._raise_instrumentation_failure()
        result = tuple(self._instrumentation_events)
        self._instrumentation_events.clear()
        return result

    def close(self) -> None:
        if not self._closed:
            try:
                if self._io is not None:
                    self._io.close()
            finally:
                try:
                    self._native.close()
                finally:
                    self._closed = True

    @property
    def simulation_io(self) -> dict[str, object] | None:
        """A detached status/schema record, never a mutable channel service."""
        if self._io is None:
            return None
        import copy
        return copy.deepcopy(self._io.manifest)

    def __enter__(self) -> "Simulator":
        self._require_open()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


def compile(
    source: Path | str,
    *,
    top: str | None = None,
    root_domain: ClockDomain | None = None,
    project: Path | str | None = None,
    profile: str | None = None,
    engine: str = "native",
    strict_uninitialized: bool = False,
    logic_state: bool = False,
) -> Program:
    """Compile one file into a reusable persistent simulation program."""

    if engine != "native":
        raise ValueError(
            f"simulation engine '{engine}' was removed; use engine='native' "
            "and --compare-with iverilog|verilator for an external RTL oracle"
        )
    source_path = validate_source_path(source)
    source_text = source_path.read_text(encoding="utf-8")
    session = _COMPILATION_WORKSPACE.file_snapshot(
        source_path,
        source_text,
        project=project,
        profile=profile,
        top=top,
        root_domain=root_domain,
    )
    selected_physical_mappings = ()

    # A selected physical profile is part of a stateful model's contract.
    # Standalone simulation has no mapping to validate.
    def has_stateful_external(module):
        contract = module.external_contract
        return bool(
            contract and contract.model_callee_identity.startswith("state:")
        ) or any(has_stateful_external(child) for child in module.children)

    if profile is not None:
        from zlang.backend.external import load_profile_external_mappings
        from zlang.project import ProjectLock, ProjectManifest

        physical = session.physical_inputs
        if physical.project_manifest is None or physical.project_lock is None:
            raise SimulationRuntimeError(
                "stateful external profile requires a locked project"
            )
        manifest = ProjectManifest.load(physical.project_manifest)
        lock = ProjectLock.load(physical.project_lock)
        selected = manifest.profiles.get(profile, {})
        if has_stateful_external(session.planning.module) or selected.get(
            "external-mappings", ()
        ):
            selected_physical_mappings = load_profile_external_mappings(
                manifest, lock, profile, session.planning.module
            )

    logic_state = logic_state or strict_uninitialized
    if logic_state:
        from zlang.simulation_plan_build import build_simulation_plan

        plan = build_simulation_plan(session.planning.module)
    else:
        plan = _load_simulation_plan(session)
    _COMPILATION_WORKSPACE.refresh(session)
    try:
        native = _compiled_native_program(plan)
    except (ValueError, RuntimeError) as error:
        raise JitUnsupportedFeatureError(str(error)) from error
    return Program(
        plan=plan,
        module=session.planning.module,
        _native=native,
        selected_ir_identity=canonical_ir_identity(session.selection.optimization_ir),
        strict_uninitialized=strict_uninitialized,
        logic_state=logic_state,
        physical_inputs=session.physical_inputs,
        simulation_blocks=session.semantic_ir.simulation_blocks,
        simulation_locals=(
            session.semantic_ir.locals if session.semantic_ir.simulation_blocks else ()
        ),
        physical_graph=(
            session.planning.implementation_graph
            if any(
                mapping.model_name is not None for mapping in selected_physical_mappings
            )
            else None
        ),
        physical_mappings=selected_physical_mappings,
    )


def load(
    source: Path | str,
    *,
    top: str | None = None,
    root_domain: ClockDomain | None = None,
    project: Path | str | None = None,
    profile: str | None = None,
    engine: str = "native",
    strict_uninitialized: bool = False,
    logic_state: bool = False,
    initial_registers: Mapping[str, str | LogicVector] | None = None,
    simulation: str | None = None,
    io_inputs: Mapping[str, Path | str] | None = None,
    io_outputs: Mapping[str, Path | str] | None = None,
) -> Simulator:
    """Compile *source* and create one persistent simulation instance."""

    return compile(
        source,
        top=top,
        root_domain=root_domain,
        project=project,
        profile=profile,
        engine=engine,
        strict_uninitialized=strict_uninitialized,
        logic_state=logic_state,
    ).create(initial_registers=initial_registers, simulation=simulation,
             io_inputs=io_inputs, io_outputs=io_outputs)


__all__ = [
    "JitUnsupportedFeatureError",
    "LogicVector",
    "LogicBit",
    "Program",
    "SimulationPlan",
    "SimulationPlanError",
    "SimulationRuntimeError",
    "SimulationInstrumentationEvent",
    "Simulator",
    "compile",
    "load",
]

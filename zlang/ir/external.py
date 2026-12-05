"""Typed backend-independent contracts for bounded external components."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import TYPE_CHECKING

from zlang.source import SourceOrigin

if TYPE_CHECKING:
    from zlang.ir.module import Module, ModuleSignature


@dataclass(frozen=True)
class ExternalModuleContract:
    """Semantic identity of one model-backed external module.

    Physical HDL names and source bytes are deliberately absent.  They are a
    backend concern and therefore cannot change semantic or canonical identity.
    """

    logical_name: str
    signature: ModuleSignature
    model_callee_identity: str
    semantic_identity: str = ""
    source_origin: SourceOrigin | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.model_callee_identity.startswith("state:") and re.fullmatch(
            r"state:(old|new|no_change):(?:priority:[A-Za-z_][A-Za-z0-9_]*:[A-Za-z_][A-Za-z0-9_]*:)?high-level:[0-9a-f]{64}",
            self.model_callee_identity,
        ) is None:
            raise ValueError("stateful external model identity is invalid")
        payload = {
            "logical_name": self.logical_name,
            "model_callee_identity": self.model_callee_identity,
            "signature": self.signature.to_data(),
        }
        expected = "extern:" + hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if self.semantic_identity and self.semantic_identity != expected:
            raise ValueError("external module semantic identity does not match contract")
        if not self.semantic_identity:
            object.__setattr__(self, "semantic_identity", expected)


def validate_clocked_memory_model(module: "Module") -> None:
    """Validate the executable subset before publishing or restoring a model."""
    from zlang.ir import expressions as expr
    from zlang.ir.interfaces import InterfaceProtocol
    from zlang.ir.module import PortDirection
    from zlang.ir.storage import MemoryCollision, MemoryPortKind, MemoryResetPolicy, MemorySignal
    from zlang.ir.types import StructType, TupleType, VecType

    if len(module.clock_domains) != 1 or len(module.memories) != 1:
        raise ValueError("stateful external model needs one clock domain and one memory")
    memory = module.memories[0]
    if (memory.async_memory or memory.read_latency != 1 or len(memory.ports) not in (1, 2)
        or any(p.kind not in {MemoryPortKind.READ, MemoryPortKind.READ_WRITE} or p.domain != module.clock_domains[0].clock for p in memory.ports)
        or not any(p.kind is MemoryPortKind.READ_WRITE for p in memory.ports)):
        raise ValueError("stateful external model needs one same-clock latency-1 read/write port")
    if len(memory.ports) == 2 and memory.collision is not MemoryCollision.READ_FIRST:
        raise ValueError("stateful dual-port model currently requires old collision")
    if len(memory.ports) == 2 and all(p.kind is MemoryPortKind.READ_WRITE for p in memory.ports) and (len(memory.write_priority) != 2 or set(memory.write_priority) != {p.name for p in memory.ports}):
        raise ValueError("stateful dual-port model requires a complete write priority")
    if (memory.contents_reset is not MemoryResetPolicy.PRESERVE
        or memory.read_data_reset is not MemoryResetPolicy.CLEAR):
        raise ValueError("stateful external memory requires preserved contents and cleared read data")
    if any((module.registers, module.next_assignments, module.rules, module.fifos,
            module.roms, module.instances, module.elaborated_instances, module.children,
            module.connections, module.hierarchical_connections,
            module.request_responses, module.aggregate_protocol_connections,
            module.csr_blocks, module.arbiters, module.simulation_blocks,
            module.request_response_connections, module.aggregate_protocol_endpoints,
            module.contracts, module.verification_scopes, module.elastic_pipeline_regions)):
        raise ValueError("stateful external model has unsupported effects")
    transition = module.resolved_transition
    if transition is not None and (transition.resources or transition.action_groups):
        raise ValueError("stateful external model has unsupported transition effects")
    if any(port.protocol is not InterfaceProtocol.WIRE
           or isinstance(port.type, (StructType, TupleType, VecType))
           for port in module.ports):
        raise ValueError("stateful external model requires scalar wire ports")
    outputs = tuple(port for port in module.ports if port.direction is PortDirection.OUTPUT)
    if len(outputs) != len(memory.ports) or len(module.assignments) != len(outputs):
        raise ValueError("stateful external model needs one output per memory port")
    referenced = set()
    for assignment in module.assignments:
        value = assignment.expression
        if (assignment.target not in outputs or not isinstance(value, expr.MemoryRef)
            or value.memory != memory.name or value.port not in {p.name for p in memory.ports}
            or value.signal is not MemorySignal.READ_DATA or value.port in referenced):
            raise ValueError("stateful external model outputs must directly read distinct memory ports")
        referenced.add(value.port)
    if (module.timing_contract is None or module.timing_contract.latency != 1
        or module.timing_contract.initiation_interval != 1):
        raise ValueError("stateful external model needs latency 1 ii 1")
    controls = tuple(item for port in memory.ports for item in
                     (port.address, port.read_enable, port.write_enable,
                      port.write_data, port.write_mask))
    input_names = {port.name for port in module.ports if port.direction is PortDirection.INPUT}
    if any(
        not (isinstance(item, expr.Constant)
             or (isinstance(item, expr.InputRef) and item.name in input_names))
        for item in controls if item is not None
    ):
        raise ValueError("stateful external memory controls must be direct inputs or constants")
    if memory.initial_value is not None and not isinstance(memory.initial_value, expr.Constant):
        raise ValueError("stateful external memory initialization must be constant")


__all__ = ["ExternalModuleContract", "validate_clocked_memory_model"]

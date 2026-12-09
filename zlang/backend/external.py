"""Backend-neutral, hash-validated physical mappings for external modules."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Mapping

from zlang.ir.external import ExternalModuleContract
from zlang.ir.module import Module
from zlang.project import ProjectLock, ProjectManifest


# Physical leaf names shared by emission and export topology publication.
EXTERNAL_INSTANCE_NAME = "external_impl"
MAPPED_MEMORY_INSTANCE_NAME = "mapped_memory"


class ExternalMappingError(ValueError):
    """A physical external mapping does not match its typed semantic contract."""


class OrdinaryMappingIncompatible(ExternalMappingError):
    """An intact model cannot use this bounded ordinary-module route."""


def _external_port_names(contract: ExternalModuleContract) -> tuple[str, ...]:
    """Return unique physical clock/reset inputs followed by data ports."""
    domain_names = tuple(dict.fromkeys(
        name
        for domain in contract.signature.clock_domains
        for name in (domain.clock, domain.reset)
    ))
    data_names = tuple(port.name for port in contract.signature.ports)
    if set(domain_names) & set(data_names):
        raise ExternalMappingError("external clock/reset and data port names overlap")
    return (*domain_names, *data_names)


@dataclass(frozen=True)
class ExternalPhysicalMapping:
    backend: str
    logical_extern_identity: str
    physical_module_name: str
    port_map: tuple[tuple[str, str], ...]
    source: bytes
    source_sha256: str
    memory_collision: str | None = None
    memory_write_priority: tuple[str, ...] = ()
    model_name: str | None = None
    operation: str | None = None
    memory_contract: tuple[tuple[str, int | str], ...] = ()

    @classmethod
    def from_text(
        cls,
        *,
        backend: str,
        logical_extern_identity: str,
        physical_module_name: str,
        port_map: tuple[tuple[str, str], ...],
        source_text: str,
        memory_collision: str | None = None,
        memory_write_priority: tuple[str, ...] = (),
    ) -> "ExternalPhysicalMapping":
        payload = source_text.encode("utf-8")
        return cls(
            backend,
            logical_extern_identity,
            physical_module_name,
            port_map,
            payload,
            hashlib.sha256(payload).hexdigest(),
            memory_collision,
            memory_write_priority,
        )

    @property
    def source_text(self) -> str:
        try:
            return self.source.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ExternalMappingError(
                "external HDL source must be UTF-8 text"
            ) from error

    def __post_init__(self) -> None:
        if self.operation not in (None, "memory"):
            raise ExternalMappingError("unsupported mapped operation")
        if self.operation == "memory" and (self.model_name is None or not self.memory_contract):
            raise ExternalMappingError("direct memory mapping requires a model and contract")
        if self.operation is None and self.memory_contract:
            raise ExternalMappingError("memory contract requires a memory operation")
        if self.backend != "direct_systemverilog":
            raise ExternalMappingError(f"unsupported external backend '{self.backend}'")
        if not self.logical_extern_identity:
            raise ExternalMappingError("external logical identity must not be empty")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", self.physical_module_name) is None:
            raise ExternalMappingError("external physical module name is not an HDL identifier")
        if hashlib.sha256(self.source).hexdigest() != self.source_sha256:
            raise ExternalMappingError("external source SHA-256 does not match source bytes")
        semantic_names = tuple(name for name, _ in self.port_map)
        physical_names = tuple(name for _, name in self.port_map)
        if len(semantic_names) != len(set(semantic_names)):
            raise ExternalMappingError("external semantic port map contains duplicates")
        if len(physical_names) != len(set(physical_names)):
            raise ExternalMappingError("external physical port map contains duplicates")
        if any(
            re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name) is None
            for name in physical_names
        ):
            raise ExternalMappingError("external physical port name is not an HDL identifier")

    def validate(self, contract: ExternalModuleContract, *, backend: str) -> None:
        if self.backend != backend:
            raise ExternalMappingError(
                f"external mapping backend is '{self.backend}', expected '{backend}'"
            )
        if self.logical_extern_identity != contract.semantic_identity:
            raise ExternalMappingError(
                f"external mapping identity does not match '{contract.logical_name}'"
            )
        expected = _external_port_names(contract)
        actual = tuple(name for name, _ in self.port_map)
        if actual != expected:
            raise ExternalMappingError(
                f"external mapping ports for '{contract.logical_name}' must be "
                f"{expected}, got {actual}"
            )
        identity = contract.model_callee_identity
        required_policy = (
            identity.split(":", 2)[1] if identity.startswith("state:") else None
        )
        if self.memory_collision != required_policy:
            raise ExternalMappingError(
                "external memory collision policy does not match model"
            )
        parts = identity.split(":")
        required_priority = (
            tuple(parts[3:5]) if len(parts) > 3 and parts[2] == "priority" else ()
        )
        if self.memory_write_priority != required_priority:
            raise ExternalMappingError(
                "external memory write priority does not match model"
            )
        self.source_text


def ordinary_module_model_identity(module: Module) -> str:
    """Identify the complete typed original even when the physical route is unsupported."""
    from zlang.opt.module_lowering import lower
    from zlang.opt.identity import canonical_ir_identity

    try:
        return "module:" + canonical_ir_identity(lower(module))
    except ValueError as error:
        raise ExternalMappingError(
            "cannot identify ordinary module model: " + str(error)
        ) from error


def ordinary_module_contract(module: Module) -> ExternalModuleContract:
    """Bind a concrete scalar module's complete semantic model to its interface."""
    from zlang.ir.interfaces import InterfaceProtocol
    from zlang.ir.types import StructType, TupleType, VecType

    if module.module_signature is None:
        raise OrdinaryMappingIncompatible(
            "mapped ordinary modules require a named interface"
        )
    if (
        module.children
        or module.elaborated_instances
        or module.request_responses
        or module.aggregate_protocol_endpoints
    ):
        raise OrdinaryMappingIncompatible(
            "mapped ordinary module must have a closed scalar boundary"
        )
    if any(
        port.protocol is not InterfaceProtocol.WIRE
        or isinstance(port.type, (StructType, TupleType, VecType))
        for port in module.ports
    ):
        raise OrdinaryMappingIncompatible(
            "mapped ordinary module requires scalar wire ports"
        )
    return ExternalModuleContract(
        module.name, module.module_signature, ordinary_module_model_identity(module)
    )


def validate_direct_memory_model(module: Module) -> tuple[str, ...]:
    """Admit one simple explicitly controlled same-clock 1RW memory."""
    from zlang.ir import expressions as expr
    from zlang.ir.storage import MemoryCollision, MemoryPortKind, MemoryResetPolicy
    if (len(module.memories) != 1 or len(module.clock_domains) != 1
        or not module.clock_domains[0].is_legacy_default or module.children
        or module.elaborated_instances or module.registers or module.rules
        or module.fifos or module.roms or module.csr_blocks or module.request_responses):
        raise OrdinaryMappingIncompatible("direct memory mapping requires one isolated legacy-domain memory")
    memory = module.memories[0]
    if (memory.async_memory or memory.read_latency != 1 or len(memory.ports) != 1
        or memory.ports[0].kind is not MemoryPortKind.READ_WRITE
        or memory.ports[0].domain != module.clock_domains[0].clock
        or memory.collision is not MemoryCollision.READ_FIRST
        or memory.contents_reset is not MemoryResetPolicy.PRESERVE
        or memory.read_data_reset is not MemoryResetPolicy.CLEAR):
        raise OrdinaryMappingIncompatible("direct memory mapping requires same-clock 1RW old collision, latency 1 and preserved contents")
    port = memory.ports[0]
    # All emitted output logic must be self-contained: this path does not
    # lower locals, additional state, protocol endpoints or verification.
    unsupported = (
        module.locals, module.functions, module.callable_definitions,
        module.next_assignments, module.connections, module.arbiters,
        module.contracts, module.pipeline_explorations, module.instances,
        module.instance_bindings, module.protocol_endpoints,
        module.hierarchical_connections, module.request_response_connections,
        module.aggregate_protocol_endpoints, module.aggregate_protocol_connections,
        module.elastic_pipeline_regions, module.verification_scopes,
        module.simulation_blocks,
    )
    from zlang.ir.storage import MemorySignal
    from zlang.ir.traversal import walk_expression
    from zlang.ir.types import BitType, BitsType, UIntType, SIntType
    from zlang.ir.interfaces import InterfaceProtocol
    if any(unsupported) or any(
        item.protocol is not InterfaceProtocol.WIRE
        or not isinstance(item.type, (BitType, BitsType, UIntType, SIntType))
        for item in module.ports
    ):
        raise OrdinaryMappingIncompatible("direct memory mapping requires scalar combinational outputs and no other logic")
    inputs = {item.name for item in module.inputs}
    outputs = {item.name for item in module.outputs}
    if len(module.assignments) != len(outputs) or {a.target.name for a in module.assignments} != outputs:
        raise OrdinaryMappingIncompatible("direct memory mapping requires one assignment per output")
    supported = (expr.InputRef, expr.Constant, expr.MemoryRef, expr.Binary)
    bitwise = {expr.BinaryOperator.BIT_AND, expr.BinaryOperator.BIT_OR,
               expr.BinaryOperator.BIT_XOR}
    observed_memory = False
    for assignment in module.assignments:
        if assignment.signal is not None or assignment.channel is not None:
            raise OrdinaryMappingIncompatible("direct memory mapping cannot drive protocol outputs")
        for value in walk_expression(assignment.expression):
            if not isinstance(value, supported):
                raise OrdinaryMappingIncompatible("unsupported direct memory output expression")
            if isinstance(value, expr.Binary) and value.operator not in bitwise:
                raise OrdinaryMappingIncompatible("unsupported direct memory output operator")
            if isinstance(value, expr.InputRef) and value.name not in inputs:
                raise OrdinaryMappingIncompatible("direct memory output has an unresolved input")
            if isinstance(value, expr.MemoryRef):
                if (value.memory != memory.name or value.port != port.name
                    or value.signal is not MemorySignal.READ_DATA):
                    raise OrdinaryMappingIncompatible("direct memory output selects an unsupported memory signal")
                observed_memory = True
    if not observed_memory:
        raise OrdinaryMappingIncompatible("direct memory mapping requires an observed memory output")
    controls = (port.address, port.read_enable, port.write_enable, port.write_data, port.write_mask)
    if any(item is None for item in controls[:4]):
        raise OrdinaryMappingIncompatible("direct memory mapping requires explicit read and write controls")
    if any(not (isinstance(item, expr.Constant) or isinstance(item, expr.InputRef) and item.name in inputs)
           for item in controls if item is not None):
        raise OrdinaryMappingIncompatible("direct memory controls must be direct inputs or constants")
    if memory.initial_value is not None and not isinstance(memory.initial_value, expr.Constant):
        raise OrdinaryMappingIncompatible("direct memory initialization must be constant")
    return ("clk", "rst", "read_enable", "write_enable", "address", "write_data",
            *(("write_mask",) if port.write_mask is not None else ()), "read_data")


def ordinary_mapping_resources(
    module: Module, mappings: tuple[ExternalPhysicalMapping, ...]
):
    """Inventory actual selected instances and bind their complete physical port maps."""
    from zlang.ir.target import ResourceInstance, SemanticPortMapping

    ordinary = tuple(item for item in mappings if item.model_name is not None)
    nodes = []

    def visit(current, path):
        mapping = next(
            (item for item in ordinary if item.model_name == current.name), None
        )
        if mapping is not None:
            identity = ".".join(path) or current.name
            nodes.append(
                ResourceInstance(
                    identity,
                    ("project.memory." if mapping.operation == "memory" else "project.module.") + current.name,
                    "user_defined_memory" if mapping.operation == "memory" else "user_defined_module",
                    (
                        ("model_identity", mapping.logical_extern_identity),
                        ("physical_module", mapping.physical_module_name),
                        ("source_sha256", mapping.source_sha256),
                        ("qualification", "unverified"),
                        *mapping.memory_contract,
                    ),
                    tuple(
                        SemanticPortMapping(physical, "port:" + logical)
                        for logical, physical in mapping.port_map
                    ),
                )
            )
        for index, child in enumerate(current.children):
            visit(child, (*path, current.elaborated_instances[index].instance.name))

    visit(module, ())
    return tuple(nodes)


def load_profile_external_mappings(
    manifest: ProjectManifest,
    lock: ProjectLock,
    profile: str | None,
    module: Module,
) -> tuple[ExternalPhysicalMapping, ...]:
    """Resolve one selected profile's pinned, local direct-SV mappings.

    The function is deliberately read-only and offline.  It binds logical
    module names from ``zlang.toml`` to semantic contract identities only after
    semantic analysis has produced the exact typed contracts.
    """

    contracts: dict[str, ExternalModuleContract] = {}
    ordinary: dict[str, list[Module]] = {}

    def visit(current: Module) -> None:
        if current.external_contract is not None:
            contract = current.external_contract
            previous = contracts.get(contract.logical_name)
            if (
                previous is not None
                and previous.semantic_identity != contract.semantic_identity
            ):
                raise ExternalMappingError(
                    f"external logical module '{contract.logical_name}' has multiple typed identities"
                )
            contracts[contract.logical_name] = contract
        else:
            ordinary.setdefault(current.name, []).append(current)
        for child in current.children:
            visit(child)

    visit(module)
    if profile is None:
        if not contracts:
            return ()
        raise ExternalMappingError(
            "external modules require a selected project profile with external-mappings"
        )
    raw_profile = manifest.profiles.get(profile)
    if not isinstance(raw_profile, Mapping):
        raise ExternalMappingError(f"unknown implementation profile '{profile}'")
    mode = raw_profile.get("mapping-mode", "required")
    if not isinstance(mode, str) or mode not in {"generic", "preferred", "required"}:
        raise ExternalMappingError(
            "mapping mode must be generic, preferred or required"
        )
    raw_names = raw_profile.get("external-mappings", ())
    if not isinstance(raw_names, tuple) or any(
        not isinstance(item, str) for item in raw_names
    ):
        raise ExternalMappingError(
            f"profile '{profile}' external-mappings must be an array of strings"
        )
    if len(raw_names) != len(set(raw_names)):
        raise ExternalMappingError(
            f"profile '{profile}' external-mappings contains duplicates"
        )
    specs = {item.name: item for item in manifest.external_mappings}
    locked = {item.name: item for item in lock.external_mappings}
    result: list[ExternalPhysicalMapping] = []
    selected_logical: set[str] = set()
    root = manifest.project_root.resolve(strict=True)
    for name in raw_names:
        spec = specs.get(name)
        pinned = locked.get(name)
        if spec is None:
            raise ExternalMappingError(
                f"profile '{profile}' selects unknown external mapping '{name}'"
            )
        if pinned is None:
            raise ExternalMappingError(
                f"external mapping '{name}' is not pinned in zlang.lock"
            )
        if (
            pinned.logical_module != spec.logical_module
            or pinned.backend != spec.backend
            or pinned.physical_module != spec.physical_module
            or pinned.memory_collision != spec.memory_collision
            or pinned.memory_write_priority != spec.memory_write_priority
            or pinned.model_identity != spec.model_identity
            or pinned.operation != spec.operation
            or (pinned.memory_width, pinned.memory_depth, pinned.memory_latency, pinned.memory_reset, pinned.memory_initial_value)
            != (spec.memory_width, spec.memory_depth, spec.memory_latency, spec.memory_reset, spec.memory_initial_value)
            or pinned.ports != spec.ports
            or tuple(item.relative_path for item in pinned.sources) != spec.sources
        ):
            raise ExternalMappingError(
                f"external mapping '{name}' differs from its zlang.lock record"
            )
        if spec.logical_module in selected_logical:
            raise ExternalMappingError(
                f"multiple physical mappings select external module '{spec.logical_module}'"
            )
        selected_logical.add(spec.logical_module)
        if spec.logical_module in ordinary and (
            mode == "generic" or raw_profile.get("architecture-mode") == "generic"
        ):
            continue
        payload_parts: list[bytes] = []
        for source in pinned.sources:
            lexical = manifest.project_root / source.relative_path
            if lexical.is_symlink():
                raise ExternalMappingError(
                    f"external source '{source.relative_path}' must not be a symlink"
                )
            try:
                path = lexical.resolve(strict=True)
                path.relative_to(root)
            except FileNotFoundError as error:
                raise ExternalMappingError(
                    f"external source '{source.relative_path}' is unavailable"
                ) from error
            except ValueError:
                raise ExternalMappingError(
                    f"external source '{source.relative_path}' escapes project root"
                ) from None
            payload = path.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            if digest != source.digest:
                raise ExternalMappingError(
                    f"external source '{source.relative_path}' is dirty: expected "
                    f"sha256:{source.digest}, found sha256:{digest}"
                )
            payload_parts.append(payload if payload.endswith(b"\n") else payload + b"\n")
        payload = b"".join(payload_parts)
        contract = contracts.get(spec.logical_module)
        ordinary_name = None
        memory_expected = None
        memory_identity = None
        if contract is None and spec.logical_module in ordinary:
            ordinary_name = spec.logical_module
            if mode == "generic" or raw_profile.get("architecture-mode") == "generic":
                continue
            models = ordinary[spec.logical_module]
            model_ids = tuple(ordinary_module_model_identity(item) for item in models)
            if len(set(model_ids)) != 1:
                raise ExternalMappingError(
                    "mapped ordinary module has multiple specializations"
                )
            if spec.model_identity != model_ids[0]:
                raise ExternalMappingError(
                    "mapped ordinary module model identity missing or stale"
                )
            try:
                if spec.operation == "memory":
                    if models[0] is not module:
                        raise OrdinaryMappingIncompatible("direct memory mapping currently requires the root module")
                    memory_expected = validate_direct_memory_model(models[0])
                    memory = models[0].memories[0]
                    if memory.initial_value is None:
                        raise OrdinaryMappingIncompatible("direct memory mapping requires a known initial value")
                    if (spec.memory_width, spec.memory_depth, spec.memory_latency, spec.memory_reset, spec.memory_initial_value) != (
                        memory.element_type.width, memory.depth, memory.read_latency, "preserve_clear", memory.initial_value.value):
                        raise OrdinaryMappingIncompatible("declared memory dimensions, latency, reset or initialization do not match")
                    if spec.memory_collision != "old" or spec.memory_write_priority:
                        raise ExternalMappingError("direct memory mapping requires declared old collision and no write priority")
                    memory_identity = model_ids[0]
                else:
                    contract = ordinary_module_contract(models[0])
            except OrdinaryMappingIncompatible:
                if mode == "preferred":
                    continue
                raise
        elif spec.model_identity is not None:
            raise ExternalMappingError(
                "model-identity is only valid for an ordinary module mapping"
            )
        if contract is None and memory_expected is None:
            raise ExternalMappingError(
                f"external mapping '{name}' targets unused logical module "
                f"'{spec.logical_module}'"
            )
        port_by_name = dict(spec.ports)
        expected = memory_expected if memory_expected is not None else _external_port_names(contract)
        port_map = tuple(
            (name, port_by_name[name]) for name in expected if name in port_by_name
        )
        if set(port_by_name) != set(expected):
            raise ExternalMappingError(
                f"external mapping ports for '{spec.logical_module}' must be {expected}"
            )
        mapping = ExternalPhysicalMapping(
            "direct_systemverilog",
            memory_identity if memory_identity is not None else contract.semantic_identity,
            spec.physical_module,
            port_map,
            payload,
            hashlib.sha256(payload).hexdigest(),
            spec.memory_collision,
            spec.memory_write_priority,
            ordinary_name,
            spec.operation,
            (("memory_width", spec.memory_width), ("memory_depth", spec.memory_depth),
             ("memory_latency", spec.memory_latency), ("memory_reset", spec.memory_reset),
             ("memory_initial_value", spec.memory_initial_value)) if spec.operation == "memory" else (),
        )
        if memory_expected is None:
            mapping.validate(contract, backend="direct_systemverilog")
        result.append(mapping)
    missing = set(contracts) - selected_logical
    if missing:
        raise ExternalMappingError(
            f"profile '{profile}' has no physical mapping for external module "
            f"'{sorted(missing)[0]}'"
        )
    return tuple(sorted(result, key=lambda item: item.logical_extern_identity))


__all__ = [
    "ExternalMappingError", "ExternalPhysicalMapping", "ordinary_module_contract", "ordinary_module_model_identity",
    "load_profile_external_mappings",
]

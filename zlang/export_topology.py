"""Physical mapping occurrences joined to typed hierarchy, never RTL text."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass

from zlang.backend.naming import rtl_hierarchy_instance_path
from zlang.backend.external import EXTERNAL_INSTANCE_NAME, MAPPED_MEMORY_INSTANCE_NAME
from zlang.export_profile import ProjectExportError
from zlang.ir.hierarchy import build_hierarchy_index


@dataclass(frozen=True)
class MappedInstance:
    source_path: str
    physical_path: str
    mapping: str
    mapping_identity: str
    physical_module: str
    source_sha256: str
    specialization_identity: str | None
    memories: tuple[dict, ...]
    clocks: tuple[dict, ...]

    def to_data(self):
        return asdict(self)


def mapped_instances(module, artifact, mappings, specs) -> tuple[MappedInstance, ...]:
    """Enumerate mapped leaves; opaque HDL children require a separate contract.

    ``external_impl`` and ``mapped_memory`` are fixed leaf names owned by the
    Direct-SV external renderers. Parent names come from the shared allocator.
    This export inventory does not change existing backend artifact schemas.
    """
    from zlang.ir.packing import packed_width

    hierarchy = build_hierarchy_index(module)
    by_identity = {item.logical_extern_identity: item for item in mappings}
    by_name = {
        item.model_name: item for item in mappings if item.model_name is not None
    }
    rows = []
    opaque = []
    for entry in hierarchy.entries:
        if any(entry.physical_path[: len(parent)] == parent for parent in opaque):
            continue
        current = entry.module
        contract = current.external_contract
        mapping = (
            by_identity.get(contract.semantic_identity)
            if contract
            else by_name.get(current.name)
        )
        if mapping is None:
            continue
        opaque.append(entry.physical_path)
        path = rtl_hierarchy_instance_path(hierarchy, entry.physical_path)
        matching_specs = [
            spec
            for spec in specs
            if spec.physical_module == mapping.physical_module_name
            and spec.logical_module
            == (contract.logical_name if contract else current.name)
        ]
        if len(matching_specs) != 1:
            raise ProjectExportError(
                "mapped instance has an ambiguous project mapping identity"
            )
        leaf = (
            MAPPED_MEMORY_INSTANCE_NAME
            if mapping.operation == "memory"
            else EXTERNAL_INSTANCE_NAME
        )
        memories = tuple(
            {
                "identity": memory.semantic_id,
                "width": packed_width(memory.element_type),
                "depth": memory.depth,
                "read_latency": memory.read_latency,
                "collision": memory.collision.value,
                "contents_reset": memory.contents_reset.value,
                "read_data_reset": memory.read_data_reset.value,
                "write_mask_width": memory.write_mask_width,
                "write_priority": list(memory.write_priority),
                "initial_value": getattr(memory.initial_value, "value", None),
                "ports": [
                    {
                        "name": port.name,
                        "kind": port.kind.value,
                        "clock": port.domain,
                        "masked": port.write_mask is not None,
                    }
                    for port in memory.ports
                ],
            }
            for memory in current.memories
        )
        clocks = tuple(
            {
                "clock": domain.clock,
                "reset": domain.reset,
                "edge": domain.edge.value,
                "reset_mode": domain.reset_mode.value,
                "reset_polarity": domain.reset_polarity.value,
                "reset_release": domain.reset_release_mode.value,
                "reset_release_cycles": domain.reset_release_cycles,
                "power_up": domain.power_up.value,
            }
            for domain in current.clock_domains
        )
        rows.append(
            MappedInstance(
                ".".join(entry.physical_path[1:]) or "$top",
                ".".join((*path, leaf)),
                matching_specs[0].name,
                mapping.logical_extern_identity,
                mapping.physical_module_name,
                mapping.source_sha256,
                entry.specialization_identity,
                memories,
                clocks,
            )
        )
    if len({item.physical_path for item in rows}) != len(rows):
        raise ProjectExportError("duplicate physical mapping paths")
    counts = Counter(item.physical_module for item in rows)
    if (
        artifact.implementation
        and artifact.implementation.architecture_template_identity
        in {
            "project.mapped_modules.v1",
            "project.mapped_memory.v1",
        }
    ):
        if counts != Counter(dict(artifact.implementation.emitted_resource_counts)):
            raise ProjectExportError(
                "mapped topology differs from emitted resource inventory"
            )
    if set(by_identity) != {item.mapping_identity for item in rows}:
        raise ProjectExportError("selected physical mapping has no emitted occurrence")
    return tuple(sorted(rows, key=lambda item: item.source_path))


def validate_synthesis_topology(netlist: dict, top: str, expected: list[dict]) -> dict:
    """Inspect real hierarchical cells; don't use source counts or cell prefixes."""
    modules = netlist.get("modules", {})
    if not isinstance(modules, dict) or top not in modules:
        raise ProjectExportError("synthesis netlist has no selected top")
    wanted = {tuple(row["physical_path"].split(".")): row["cell"] for row in expected}
    if len(wanted) != len(expected):
        raise ProjectExportError("duplicate expected macro paths")
    macro_types = set(wanted.values())
    observed = {}

    def walk(name, path, stack):
        if name in stack:
            raise ProjectExportError("recursive synthesis hierarchy")
        definition = modules.get(name)
        if not isinstance(definition, dict):
            raise ProjectExportError(f"unresolved synthesis module '{name}'")
        attrs = definition.get("attributes", {})
        if any(str(attrs.get(key, "0")).strip("0") for key in ("blackbox", "whitebox")):
            raise ProjectExportError(f"undeclared opaque synthesis cell '{name}'")
        for instance, cell in definition.get("cells", {}).items():
            child_path = (*path, instance)
            cell_type = cell["type"]
            if cell_type in macro_types:
                observed[child_path] = cell_type
            elif cell_type in modules:
                walk(cell_type, (*path, instance), (*stack, name))
            elif not cell_type.startswith("$"):
                raise ProjectExportError(f"undeclared synthesis cell '{cell_type}'")

    walk(top, (), ())
    if observed != wanted:
        raise ProjectExportError(
            "synthesis macro topology differs from declared physical paths/cells"
        )
    return {
        "macros": {".".join(path): cell for path, cell in observed.items()},
        "count": len(observed),
    }

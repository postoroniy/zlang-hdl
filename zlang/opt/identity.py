"""Content identities for complete canonical optimization IR."""

from __future__ import annotations

from dataclasses import replace

from zlang.common import stable_digest
from zlang.ir.packing import PACKING_LAYOUT_SCHEMA
from zlang.opt.ir import CanonicalModule, OptimizationStage
from zlang.opt.render import render_identity


CANONICAL_IR_IDENTITY_SCHEMA = "zlang-canonical-ir-content-v21"


def canonical_ir_identity(module: CanonicalModule) -> str:
    """Return the origin-insensitive identity of one canonical IR stage.

    The stage is both present in the canonical rendering and repeated in the
    hash envelope.  The explicit envelope makes future serialization changes
    versioned rather than silently changing the meaning of an existing key.
    """

    prefix = {
        OptimizationStage.HIGH_LEVEL: "high-level",
        OptimizationStage.SELECTED_ARCHITECTURE: "selected",
    }[module.stage]
    return prefix + ":" + stable_digest(
        {
            "schema": CANONICAL_IR_IDENTITY_SCHEMA,
            "packing_layout_schema": PACKING_LAYOUT_SCHEMA,
            "stage": module.stage.value,
            "canonical_ir": render_identity(module),
        }
    )


def stateful_external_model_identity(module: CanonicalModule) -> str:
    """Hash the immutable high-level 1RW model and its declared collision mode."""
    if len(module.memories) != 1:
        raise ValueError("stateful external model requires exactly one memory")
    policy = {"read_first": "old", "write_first": "new", "no_change": "no_change"}[
        module.memories[0].collision.value
    ]
    canonical = replace(module, external_contract=None, stage=OptimizationStage.HIGH_LEVEL)
    priority = module.memories[0].write_priority
    priority_part = ("priority:" + ":".join(priority) + ":") if len(priority) == 2 else ""
    return "state:" + policy + ":" + priority_part + canonical_ir_identity(canonical)


__all__ = ["CANONICAL_IR_IDENTITY_SCHEMA", "canonical_ir_identity", "stateful_external_model_identity"]

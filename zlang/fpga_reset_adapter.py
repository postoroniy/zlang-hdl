"""Explicit physical reset-polarity adapter for scalar FPGA board interfaces."""
from __future__ import annotations

import re

from zlang.backend.systemverilog import emit_target_artifact
from zlang.compiler import compile_source
from zlang.ir.equivalence import BindingSide


def adapt_board_reset(module, artifact, board):
    """Connect an active-low board reset to a synchronous active-high core."""
    domains = module.clock_domains
    if (
        len(domains) != 1
        or domains[0].edge.value != "rising"
        or domains[0].reset_mode.value != "synchronous"
        or domains[0].reset_polarity.value != "active_high"
        or domains[0].clock != board["clock"]
        or board["reset_mode"] != "synchronous"
        or board["reset_polarity"] != "active_low"
    ):
        raise ValueError("reset adapter requires a matching single synchronous clock domain")
    domain = domains[0]
    if domain.reset is None:
        raise ValueError("reset adapter requires an explicit core reset")

    wrapper_name = "ZlangBoardResetAdapter"
    if artifact.module == wrapper_name:
        raise ValueError("reserved FPGA reset adapter top name")
    clock, reset = board["clock"], board["reset"]
    public_ports = {clock: "input", reset: "input"}
    reset_logic = ""
    core_reset = f"~{reset}"
    if board.get("synchronize_reset_release", False):
        # An external pushbutton may change between clock edges. Assert reset
        # immediately and release it only after two rising edges.
        reset_logic = f"""  (* ASYNC_REG = "TRUE" *) reg [1:0] zlang$reset_release = 2'b00;
  always @(posedge {clock} or negedge {reset}) begin
    if (!{reset}) zlang$reset_release <= 2'b00;
    else zlang$reset_release <= {{zlang$reset_release[0], 1'b1}};
  end
"""
        core_reset = "~zlang$reset_release[1]"
    connections = {}
    declared = []
    bindings = [b for b in artifact.bindings if b.side is BindingSide.IMPLEMENTATION and b.physical_available]
    expected = {leaf.external_name for leaf in module.top_physical_abi.leaves}
    if len(bindings) != len(expected) or {b.rtl_path for b in bindings} != expected:
        raise ValueError("reset adapter requires a complete top-level physical ABI")
    for binding in bindings:
        logical = ".".join(binding.member_path)
        rtl = binding.rtl_path
        if (
            binding.width != 1
            or binding.rtl_module != artifact.module
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", logical)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", rtl)
        ):
            raise ValueError("reset adapter requires scalar top-level physical ports")
        if logical == domain.clock:
            connections[rtl] = clock
        elif logical == domain.reset:
            connections[rtl] = core_reset
        else:
            if logical in public_ports:
                raise ValueError(f"reset adapter port name collision: {logical}")
            output = binding.role.value == "output"
            public_ports[logical] = "output" if output else "input"
            declared.append(f"{'out' if output else 'in'} {logical}:bit")
            if output:
                declared.append(f"{logical}=0")
            connections[rtl] = logical

    interface = compile_source(
        f"module {wrapper_name} {{ clock {clock}\n"
        f"reset {reset} @{clock} {{ mode synchronous polarity active_low power_up unspecified }}\n"
        + "\n".join(declared) + "\n}"
    )
    interface_artifact = emit_target_artifact(interface.ir, interface.implementation_graph)
    ports = ", ".join(f"{direction} wire {name}" for name, direction in public_ports.items())
    conns = ", ".join(f".{name}({expr})" for name, expr in connections.items())
    wrapper = f"module {wrapper_name}({ports});\n{reset_logic}  {artifact.module} core({conns});\nendmodule\n"
    return interface.ir, interface_artifact, wrapper

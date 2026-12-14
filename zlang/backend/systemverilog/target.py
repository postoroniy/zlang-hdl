"""Direct-SystemVerilog emission for selected source-described resource graphs."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from zlang.backend import manifest as backend_manifest
from zlang.backend.companions import collect_rom_companions
from zlang.backend.systemverilog.sequential import clock_event, reset_asserted
from zlang.backend.systemverilog import expression as sv_expression
from zlang.backend.systemverilog import boundary as sv_boundary
from zlang.backend.systemverilog import module_rendering as sv_module_rendering
from zlang.backend.systemverilog import storage as sv_storage
from zlang.backend.systemverilog import rendering as sv_rendering
from zlang.backend.systemverilog.context import emission_scope, top_boundary_scope
from zlang.backend.systemverilog import emitter as sv_emitter
from zlang.ir import expressions as expr
from zlang.ir.physical_types import signed_arithmetic_port_width
from zlang.ir import module as ir_module
from zlang.ir.target import ImplementationGraph, ResourceDefinition, ResourceInstance
from zlang.ir import types as ir_types
from zlang.target_catalog import load_target
from zlang.target_fpga_bindings import DSP_BINDINGS, BRAM_BINDINGS
from zlang.pipeline_scheduling import erase_pipeline_timing


def _implementation_output(module: ir_module.Module, conversion: expr.Expression) -> str | None:
    """Resolve the source output from typed implementation identity only."""

    exploration = next(
        (
            item
            for item in module.pipeline_explorations
            if item.source_expression == conversion
        ),
        None,
    )
    if exploration is not None:
        return exploration.output
    assignment = next(
        (
            item
            for item in module.assignments
            if isinstance(item.expression, expr.Pipeline)
            and erase_pipeline_timing(item.expression) == conversion
            and hasattr(item.target, "name")
        ),
        None,
    )
    return assignment.target.name if assignment is not None else None


def emit_target(module: ir_module.Module, graph: ImplementationGraph, *, simulation_model: bool = False) -> str:
    """Emit one already-selected graph; no semantic matching occurs here."""
    unsupported_domains = tuple(
        domain for domain in module.clock_domains if not domain.is_legacy_default
    )
    if unsupported_domains:
        raise sv_emitter.SystemVerilogEmissionError(
            "selected DSP/BRAM resource emission supports only the legacy "
            "rising-edge synchronous active-high reset contract; non-default "
            "physical reset contracts require a target resource binding that "
            "advertises exact reset support",
            code="ZL-BACKEND-TARGET-PHYSICAL-RESET",
        )
    if (
        not graph.is_generic
        and graph.realization_backend != "direct_systemverilog"
    ):
        raise sv_emitter.SystemVerilogEmissionError(
            "direct SystemVerilog cannot emit an implementation graph realized "
            f"by '{graph.realization_backend}'"
        )
    if graph.is_generic:
        raise sv_emitter.SystemVerilogEmissionError("generic implementation graphs use the ordinary direct-SV emitter")
    if graph.target_identity is None:
        raise sv_emitter.SystemVerilogEmissionError("selected resource graph has no target identity")
    target, _, definitions = load_target(graph.target_identity)
    resources = {item.identity: item for item in definitions}
    node_definitions: dict[str, ResourceDefinition] = {}
    emitters: set[str] = set()
    for node in graph.resources:
        definition = resources.get(node.resource_definition_identity)
        if definition is None:
            raise sv_emitter.SystemVerilogEmissionError(
                f"backend cannot emit selected resource '{node.resource_definition_identity}' on target '{target.identity}'"
            )
        binding = dict(definition.backend_bindings).get("systemverilog")
        if binding not in {"dsp48e1_explicit", "xilinx_bram_inference", *DSP_BINDINGS, *BRAM_BINDINGS}:
            raise sv_emitter.SystemVerilogEmissionError(
                f"backend cannot emit selected resource '{definition.identity}': "
                f"unsupported systemverilog binding '{binding or 'missing'}'",
                code="ZL-BACKEND-BINDING",
                fixes=("select a resource with a supported SystemVerilog binding",),
            )
        node_definitions[node.identity] = definition
        emitters.add(binding)
    with emission_scope(module.name):
        boundary = sv_boundary._build_top_boundary_plan(module)
        with top_boundary_scope(boundary):
            if len(emitters) == 1 and emitters <= DSP_BINDINGS.keys():
                from zlang.backend.systemverilog.fpga_dsp import emit_fpga_dsp
                return emit_fpga_dsp(module, graph, node_definitions, simulation_model)
            if emitters == {"dsp48e1_explicit"}:
                if graph.resources and all(dict(item.configuration).get("parallel_bilinear") == 1
                                           for item in graph.resources):
                    from zlang.backend.systemverilog.bilinear import emit_parallel_products
                    return emit_parallel_products(module, graph, simulation_model)
                # Signed-product graphs carry one explicit accumulator mode per
                # resource instance. This is a graph/configuration property, not a
                # source-name or RTL-text heuristic. Keep the older symmetric FIR
                # emitter unchanged and use the ordered-cascade emitter for FFT paths.
                if graph.resources and all(
                    "accumulator_mode" in dict(item.configuration)
                    for item in graph.resources
                ):
                    packed = _emit_signed_product_dsp48e1_graph(
                        module, graph, node_definitions, simulation_model
                    )
                else:
                    packed = _emit_dsp48e1_graph(
                        module, graph, node_definitions, simulation_model
                    )
            elif (emitters == {"xilinx_bram_inference"} or (len(emitters) == 1 and emitters <= BRAM_BINDINGS)) and len(graph.resources) == 1:
                if dict(graph.resources[0].configuration).get("fifo_memory") == 1:
                    packed = sv_emitter._emit_target_async_fifo(module)
                else:
                    packed = (
                        "`default_nettype none\n"
                        + sv_storage._emit_memory(module, ram_style="block")
                        + "`default_nettype wire\n"
                    )
            else:
                raise sv_emitter.SystemVerilogEmissionError(
                    "selected resource graph mixes unsupported physical emitters"
                )
    return packed


def _mapping(node: ResourceInstance, port: str):
    item = next((value for value in node.semantic_mappings if value.resource_port == port), None)
    if item is None or item.expression is None:
        raise sv_emitter.SystemVerilogEmissionError(
            f"selected resource '{node.identity}' has no expression mapping for port '{port}'"
        )
    return item.expression


def _optional_mapping(node: ResourceInstance, port: str):
    item = next(
        (value for value in node.semantic_mappings if value.resource_port == port),
        None,
    )
    return item.expression if item is not None else None


def _configuration(node: ResourceInstance) -> dict[str, int | str]:
    return dict(node.configuration)


def _dsp48e1_parameters(
    config: dict[str, int | str], *, terminal: bool,
) -> tuple[tuple[str, int], ...]:
    """Return source-described DSP register settings for one instance."""
    return (
        ("ACASCREG", 0), ("ADREG", int(config.get("adreg", 0))),
        ("ALUMODEREG", 0), ("AREG", int(config.get("areg", 0))),
        ("BCASCREG", 0), ("BREG", int(config.get("breg", 0))),
        ("CARRYINREG", 0), ("CARRYINSELREG", 0),
        ("CREG", int(config.get("creg", 0))),
        ("DREG", int(config.get("dreg", 0))), ("INMODEREG", 0),
        ("MREG", int(config.get("mreg", 0))), ("OPMODEREG", 0),
        ("PREG", int(config.get("preg", 0)) or (
            int(config.get("terminal_preg", 0)) if terminal else 0
        )),
    )


def _signed_extend(value, width: int) -> str:
    rendered = sv_expression._expression(value)
    source_width = signed_arithmetic_port_width(value.type)
    if source_width > width:
        raise sv_emitter.SystemVerilogEmissionError(
            f"selected expression width {source_width} exceeds physical port width {width}"
        )
    if isinstance(value.type, (ir_types.UIntType, ir_types.UFixedType)):
        widened = f"$signed({{1'b0, {rendered}}})"
    else:
        widened = f"$signed({rendered})"
    if source_width == width:
        return widened
    # A sized SystemVerilog cast preserves the signed value while making the
    # physical port width explicit.  It also works for packed-vector slices,
    # for which a second indexing operation is not portable across tools.
    return f"{width}'({widened})"


def _physical_result_expression(boundary: expr.Expression, accumulator: str) -> str:
    """Project a DSP accumulator through the exact typed public boundary."""

    if isinstance(boundary, expr.FixedConvert) and isinstance(
        boundary.expression.type, ir_types.FixedType
    ):
        accumulator_type = ir_types.FixedType(48, boundary.expression.type.fraction)
        conversion = replace(
            boundary,
            expression=expr.InputRef(accumulator, accumulator_type),
        )
        return sv_expression._expression(conversion)
    if isinstance(boundary.type, (ir_types.FixedType, ir_types.SIntType)):
        return f"$signed({accumulator}[{boundary.type.width - 1}:0])"
    if isinstance(boundary.type, (ir_types.UFixedType, ir_types.UIntType)):
        return f"{accumulator}[{boundary.type.width - 1}:0]"
    raise sv_emitter.SystemVerilogEmissionError(
        "selected DSP graph has no exact integer/fixed result boundary"
    )


def _emit_signed_product_dsp48e1_graph(module, graph, _definitions, simulation_model):
    """Emit an ordered exact signed-product cascade from a selected graph.

    The mapper has already proved typed widths, signedness, accumulator modes,
    inventory and dedicated-link topology. This emitter consumes those graph
    facts only; it does not rediscover arithmetic from source names or RTL
    text. The first physical slice is scalar and covers the FFT real/imag
    two-term reduction. Complex/aggregate pipeline outputs remain excluded.
    """
    if not graph.resources or len(graph.dedicated_edges) != len(graph.resources) - 1:
        raise sv_emitter.SystemVerilogEmissionError(
            "signed-product DSP cascade requires one dedicated edge between adjacent resources"
        )
    if module.clock is None or module.reset is None:
        raise sv_emitter.SystemVerilogEmissionError(
            "selected signed-product cascade requires one explicit clock and reset"
        )
    physical_names = {
        item.identity: f"zlang_sp_dsp{index}"
        for index, item in enumerate(graph.resources)
    }
    for index, edge in enumerate(graph.dedicated_edges):
        source = graph.resources[index].identity
        destination = graph.resources[index + 1].identity
        actual = (
            edge.source_instance, edge.source_port,
            edge.destination_instance, edge.destination_port, edge.width,
        )
        expected = (source, "pcout", destination, "pcin", 48)
        if actual != expected or edge.kind != "pcascade":
            raise sv_emitter.SystemVerilogEmissionError(
                "illegal signed-product dedicated edge: expected adjacent 48-bit PCOUT -> PCIN cascade"
            )

    ports = sv_boundary._physical_port_declarations(module)
    lines: list[str] = [
        "  // Selected ordered signed-product target implementation graph.",
    ]
    for index, node in enumerate(graph.resources):
        config = _configuration(node)
        mode = config.get("accumulator_mode")
        if mode not in {
            "accumulator_plus_product",
            "accumulator_minus_product",
            "product_minus_accumulator",
        }:
            raise sv_emitter.SystemVerilogEmissionError(
                f"signed-product resource '{node.identity}' has unsupported accumulator mode '{mode}'"
            )
        physical = physical_names[node.identity]
        a_value = _mapping(node, "a")
        b_value = _mapping(node, "b")
        p_value = _mapping(node, "p")
        d_value = _optional_mapping(node, "d")
        if a_value.type.width > 25 or b_value.type.width > 18:
            raise sv_emitter.SystemVerilogEmissionError(
                f"signed-product resource '{node.identity}' mapping exceeds DSP48E1 ports"
            )
        terminal = index == len(graph.resources) - 1
        parameter_text = ",\n".join(
            f"    .{name}({value})"
            for name, value in _dsp48e1_parameters(config, terminal=terminal)
        )
        external_accumulator = _optional_mapping(node, "pcin")
        pcin = (
            _signed_extend(external_accumulator, 48)
            if external_accumulator is not None
            else (
                "48'sd0" if index == 0
                else f"{physical_names[graph.resources[index - 1].identity]}_pcout"
            )
        )
        # With OPMODE selecting X=M, Y=0 and Z=PCIN, ALUMODE 0011 is
        # Z-(X-Y-CIN), i.e. the source-advertised accumulator-minus-product.
        alumode = {
            "accumulator_plus_product": "4'b0000",
            "accumulator_minus_product": "4'b0011",
            "product_minus_accumulator": "4'b0001",
        }[mode]
        carryin = "1'b1" if mode == "product_minus_accumulator" else "1'b0"
        model_parameters = (
            f",\n    .ZLANG_A_WIDTH({signed_arithmetic_port_width(a_value.type)})"
            f",\n    .ZLANG_D_WIDTH({1 if d_value is None else signed_arithmetic_port_width(d_value.type)})"
            f",\n    .ZLANG_B_WIDTH({signed_arithmetic_port_width(b_value.type)})"
            f",\n    .ZLANG_PRE_WIDTH({int(config.get('preadd_physical_width', signed_arithmetic_port_width(a_value.type)))})"
            f",\n    .ZLANG_ACC_WIDTH({signed_arithmetic_port_width(p_value.type)})"
            if simulation_model else ""
        )
        lines.extend((
            f"  logic signed [24:0] {physical}_a;",
            f"  logic signed [24:0] {physical}_d;",
            f"  logic signed [17:0] {physical}_b;",
            f"  logic signed [47:0] {physical}_p;",
            f"  logic signed [47:0] {physical}_pcout;",
            f"  assign {physical}_a = {_signed_extend(a_value, 25)};",
            f"  assign {physical}_d = "
            + ("25'sd0;" if d_value is None else f"{_signed_extend(d_value, 25)};"),
            f"  assign {physical}_b = {_signed_extend(b_value, 18)};",
            "  DSP48E1 #(",
            parameter_text + ",",
            '    .A_INPUT("DIRECT"),',
            '    .B_INPUT("DIRECT"),',
            '    .USE_DPORT("TRUE"),',
            '    .USE_MULT("MULTIPLY"),',
            f'    .USE_SIMD("ONE48"){model_parameters}',
            f"  ) {physical}_primitive (",
            f"    .A({{{{5{{{physical}_a[24]}}}}, {physical}_a}}),",
            f"    .D({physical}_d), .B({physical}_b), .C(48'sd0),",
            f"    .ACIN(30'sd0), .BCIN(18'sd0), .PCIN({pcin}),",
            "    .CARRYCASCIN(1'b0), .MULTSIGNIN(1'b0),",
            f"    .ALUMODE({alumode}), .CARRYIN({carryin}), .CARRYINSEL(3'b000),",
            "    .INMODE(5'b00100), .OPMODE(7'b0010101),",
            f"    .CLK({sv_rendering._identifier(module.clock)}),",
            "    .CEA1(1'b1), .CEA2(1'b1), .CEAD(1'b1), .CEALUMODE(1'b1),",
            "    .CEB1(1'b1), .CEB2(1'b1), .CEC(1'b1), .CECARRYIN(1'b1),",
            "    .CECTRL(1'b1), .CED(1'b1), .CEINMODE(1'b1), .CEM(1'b1), .CEP(1'b1),",
            f"    .RSTA({sv_rendering._identifier(module.reset)}), .RSTB({sv_rendering._identifier(module.reset)}),",
            f"    .RSTC({sv_rendering._identifier(module.reset)}), .RSTD({sv_rendering._identifier(module.reset)}),",
            f"    .RSTM({sv_rendering._identifier(module.reset)}), .RSTP({sv_rendering._identifier(module.reset)}),",
            f"    .RSTCTRL({sv_rendering._identifier(module.reset)}), .RSTINMODE({sv_rendering._identifier(module.reset)}),",
            f"    .RSTALUMODE({sv_rendering._identifier(module.reset)}), .RSTALLCARRYIN({sv_rendering._identifier(module.reset)}),",
            f"    .P({physical}_p), .PCOUT({physical}_pcout)",
            "  );",
        ))

    conversion = graph.quantization
    if conversion is None:
        raise sv_emitter.SystemVerilogEmissionError(
            "selected signed-product cascade has no typed result boundary"
        )
    physical_result = _physical_result_expression(
        conversion,
        "zlang_signed_product_acc",
    )
    last_physical = physical_names[graph.resources[-1].identity]
    register_assignment = next(
        (item for item in module.next_assignments if item.expression == conversion), None
    )
    if register_assignment is not None and isinstance(register_assignment.target, ir_module.Register):
        final_register = _final_conversion_register(module, register_assignment.target)
        output_assignment = next(
            (item for item in module.assignments
             if isinstance(item.expression, expr.RegisterRef)
             and item.expression.name == final_register.name), None,
        )
        if output_assignment is None or not hasattr(output_assignment.target, "name"):
            raise sv_emitter.SystemVerilogEmissionError(
                "selected signed-product cascade output register is not exposed by one module output"
            )
        lines.extend((
            "  logic signed [47:0] zlang_signed_product_acc;",
            f"  logic signed [{final_register.type.width - 1}:0] {sv_rendering._identifier(final_register.name)};",
            f"  assign zlang_signed_product_acc = {last_physical}_p;",
            f"  always_ff @({clock_event(module, sv_rendering._identifier)}) begin",
            f"    if ({reset_asserted(module, sv_rendering._identifier)}) {sv_rendering._identifier(final_register.name)} <= {sv_expression._expression(final_register.initial)};",
            f"    else {sv_rendering._identifier(final_register.name)} <= {physical_result};",
            "  end",
            f"  assign {sv_rendering._identifier(output_assignment.target.name)} = {sv_rendering._identifier(final_register.name)};",
        ))
    else:
        output = _implementation_output(module, conversion)
        if output is None:
            raise sv_emitter.SystemVerilogEmissionError(
                "selected signed-product cascade has neither a registered boundary nor a typed implementation pipeline region"
            )
        compensation = sum(
            item.cycles for item in (
                graph.timing_dag.compensation_delays if graph.timing_dag else ()
            )
        )
        output_registers = 1 + compensation
        names = tuple(
            f"__target_result_q{index}" for index in range(output_registers)
        )
        lines.extend((
            "  logic signed [47:0] zlang_signed_product_acc;",
            *(f"  logic signed [{conversion.type.width - 1}:0] {name};" for name in names),
            f"  assign zlang_signed_product_acc = {last_physical}_p;",
            f"  always_ff @({clock_event(module, sv_rendering._identifier)}) begin",
            f"    if ({reset_asserted(module, sv_rendering._identifier)}) begin",
            *(f"      {name} <= '0;" for name in names),
            "    end else begin",
            f"      {names[0]} <= {physical_result};",
            *(f"      {names[index]} <= {names[index - 1]};"
              for index in range(1, len(names))),
            "    end",
            "  end",
            f"  assign {sv_rendering._identifier(output)} = {names[-1]};",
        ))
    top = sv_module_rendering._module(module, ports, lines).rstrip()
    model = _dsp48e1_simulation_model() + "\n" if simulation_model else ""
    return f"`default_nettype none\n{model}{top}\n`default_nettype wire\n"


def _emit_dsp48e1_graph(module, graph, _definitions, simulation_model):
    if len(graph.resources) != 4 or len(graph.dedicated_edges) != 3:
        raise sv_emitter.SystemVerilogEmissionError("bounded DSP cascade emitter requires four resources and three dedicated edges")
    if module.clock is None or module.reset is None:
        raise sv_emitter.SystemVerilogEmissionError("selected DSP cascade requires one explicit clock and reset")
    for index, edge in enumerate(graph.dedicated_edges):
        expected = (f"dsp{index}", "pcout", f"dsp{index + 1}", "pcin", 48)
        actual = (edge.source_instance, edge.source_port, edge.destination_instance,
                  edge.destination_port, edge.width)
        if actual != expected or edge.kind != "pcascade":
            raise sv_emitter.SystemVerilogEmissionError(
                f"illegal dedicated edge '{edge.identity}': expected adjacent 48-bit PCOUT -> PCIN cascade"
            )
    ports = sv_boundary._physical_port_declarations(module)
    lines: list[str] = ["  // Selected source-described target implementation graph."]
    for node in graph.resources:
        config = _configuration(node)
        terminal = node.identity == graph.resources[-1].identity
        a_mapping = _mapping(node, "a")
        d_mapping = _mapping(node, "d")
        b_mapping = _mapping(node, "b")
        lines.extend((
            f"  logic signed [24:0] {node.identity}_a;",
            f"  logic signed [24:0] {node.identity}_d;",
            f"  logic signed [17:0] {node.identity}_b;",
            f"  logic signed [47:0] {node.identity}_p;",
            f"  logic signed [47:0] {node.identity}_pcout;",
            f"  assign {node.identity}_a = {_signed_extend(a_mapping, 25)};",
            f"  assign {node.identity}_d = {_signed_extend(d_mapping, 25)};",
            f"  assign {node.identity}_b = {_signed_extend(b_mapping, 18)};",
        ))
        pcin = "48'sd0" if node.identity == "dsp0" else f"dsp{int(node.identity[3:]) - 1}_pcout"
        parameters = _dsp48e1_parameters(config, terminal=terminal)
        parameter_text = ",\n".join(f"    .{name}({value})" for name, value in parameters)
        model_parameters = (
            f",\n    .ZLANG_A_WIDTH({signed_arithmetic_port_width(a_mapping.type)})"
            f",\n    .ZLANG_D_WIDTH({signed_arithmetic_port_width(d_mapping.type)})"
            f",\n    .ZLANG_B_WIDTH({signed_arithmetic_port_width(b_mapping.type)})"
            if simulation_model else ""
        )
        lines.extend((
            "  DSP48E1 #(",
            parameter_text + ",",
            '    .A_INPUT("DIRECT"),',
            '    .B_INPUT("DIRECT"),',
            '    .USE_DPORT("TRUE"),',
            '    .USE_MULT("MULTIPLY"),',
            f'    .USE_SIMD("ONE48"){model_parameters}',
            f"  ) {node.identity}_primitive (",
            f"    .A({{{{5{{{node.identity}_a[24]}}}}, {node.identity}_a}}),",
            f"    .D({node.identity}_d), .B({node.identity}_b), .C(48'sd0),",
            f"    .ACIN(30'sd0), .BCIN(18'sd0), .PCIN({pcin}),",
            "    .CARRYCASCIN(1'b0), .MULTSIGNIN(1'b0),",
            "    .ALUMODE(4'b0000), .CARRYIN(1'b0), .CARRYINSEL(3'b000),",
            "    .INMODE(5'b00100), .OPMODE(7'b0010101),",
            f"    .CLK({sv_rendering._identifier(module.clock)}),",
            "    .CEA1(1'b1), .CEA2(1'b1), .CEAD(1'b1), .CEALUMODE(1'b1),",
            "    .CEB1(1'b1), .CEB2(1'b1), .CEC(1'b1), .CECARRYIN(1'b1),",
            "    .CECTRL(1'b1), .CED(1'b1), .CEINMODE(1'b1), .CEM(1'b1), .CEP(1'b1),",
            f"    .RSTA({sv_rendering._identifier(module.reset)}), .RSTB({sv_rendering._identifier(module.reset)}),",
            f"    .RSTC({sv_rendering._identifier(module.reset)}), .RSTD({sv_rendering._identifier(module.reset)}),",
            f"    .RSTM({sv_rendering._identifier(module.reset)}), .RSTP({sv_rendering._identifier(module.reset)}),",
            f"    .RSTCTRL({sv_rendering._identifier(module.reset)}), .RSTINMODE({sv_rendering._identifier(module.reset)}),",
            f"    .RSTALUMODE({sv_rendering._identifier(module.reset)}), .RSTALLCARRYIN({sv_rendering._identifier(module.reset)}),",
            f"    .P({node.identity}_p), .PCOUT({node.identity}_pcout)",
            "  );",
        ))
    conversion = graph.quantization
    if not isinstance(conversion, expr.FixedConvert) or not isinstance(conversion.expression.type, ir_types.FixedType):
        raise sv_emitter.SystemVerilogEmissionError("selected DSP cascade has no typed final fixed-point conversion")
    physical_accumulator_type = ir_types.FixedType(48, conversion.expression.type.fraction)
    physical_conversion = replace(
        conversion,
        expression=expr.InputRef("dsp_acc", physical_accumulator_type),
    )
    register_assignment = next(
        (item for item in module.next_assignments if item.expression == conversion), None
    )
    if register_assignment is not None and isinstance(register_assignment.target, ir_module.Register):
        final_register = _final_conversion_register(module, register_assignment.target)
        output_assignment = next(
            (item for item in module.assignments
             if isinstance(item.expression, expr.RegisterRef)
             and item.expression.name == final_register.name), None,
        )
        if output_assignment is None or not hasattr(output_assignment.target, "name"):
            raise sv_emitter.SystemVerilogEmissionError("selected DSP cascade output register is not exposed by one module output")
        lines.extend((
            "  logic signed [47:0] dsp_acc;",
            f"  logic signed [{final_register.type.width - 1}:0] {sv_rendering._identifier(final_register.name)};",
            "  assign dsp_acc = dsp3_p;",
            f"  always_ff @({clock_event(module, sv_rendering._identifier)}) begin",
            f"    if ({reset_asserted(module, sv_rendering._identifier)}) {sv_rendering._identifier(final_register.name)} <= {sv_expression._expression(final_register.initial)};",
            f"    else {sv_rendering._identifier(final_register.name)} <= {sv_expression._expression(physical_conversion)};",
            "  end",
            f"  assign {sv_rendering._identifier(output_assignment.target.name)} = {sv_rendering._identifier(final_register.name)};",
        ))
    else:
        output = _implementation_output(module, conversion)
        if output is None:
            raise sv_emitter.SystemVerilogEmissionError(
                "selected DSP cascade has neither a registered boundary nor a typed implementation pipeline region"
            )
        compensation = sum(
            item.cycles for item in (
                graph.timing_dag.compensation_delays if graph.timing_dag else ()
            )
        )
        output_registers = 1 + compensation
        names = tuple(f"__target_result_q{index}" for index in range(output_registers))
        lines.extend((
            "  logic signed [47:0] dsp_acc;",
            *(f"  logic signed [{conversion.type.width - 1}:0] {name};" for name in names),
            "  assign dsp_acc = dsp3_p;",
            f"  always_ff @({clock_event(module, sv_rendering._identifier)}) begin",
            f"    if ({reset_asserted(module, sv_rendering._identifier)}) begin",
            *(f"      {name} <= '0;" for name in names),
            "    end else begin",
            f"      {names[0]} <= {sv_expression._expression(physical_conversion)};",
            *(f"      {names[index]} <= {names[index - 1]};"
              for index in range(1, len(names))),
            "    end",
            "  end",
            f"  assign {sv_rendering._identifier(output)} = {names[-1]};",
        ))
    top = sv_module_rendering._module(module, ports, lines).rstrip()
    model = _dsp48e1_simulation_model() + "\n" if simulation_model else ""
    return f"`default_nettype none\n{model}{top}\n`default_nettype wire\n"


def _final_conversion_register(module: ir_module.Module, first: ir_module.Register) -> ir_module.Register:
    current = first
    visited = {current.name}
    while not any(
        isinstance(item.expression, expr.RegisterRef) and item.expression.name == current.name
        for item in module.assignments
    ):
        followers = tuple(
            item.target for item in module.next_assignments
            if isinstance(item.target, ir_module.Register)
            and isinstance(item.expression, expr.RegisterRef)
            and item.expression.name == current.name
        )
        if len(followers) != 1 or followers[0].name in visited:
            raise sv_emitter.SystemVerilogEmissionError(
                "selected DSP cascade has no deterministic output-delay chain"
            )
        current = followers[0]
        visited.add(current.name)
    return current


def _dsp48e1_simulation_model() -> str:
    return r'''module DSP48E1 #(
  parameter integer ACASCREG=0, ADREG=0, ALUMODEREG=0, AREG=0,
  parameter integer BCASCREG=0, BREG=0, CARRYINREG=0, CARRYINSELREG=0,
  parameter integer CREG=0, DREG=0, INMODEREG=0, MREG=0, OPMODEREG=0, PREG=0,
  parameter A_INPUT="DIRECT", B_INPUT="DIRECT", USE_DPORT="TRUE",
  parameter USE_MULT="MULTIPLY", USE_SIMD="ONE48",
  parameter integer ZLANG_A_WIDTH=25, ZLANG_D_WIDTH=25,
  parameter integer ZLANG_B_WIDTH=18, ZLANG_PRE_WIDTH=25,
  parameter integer ZLANG_ACC_WIDTH=48
) (
  input wire logic [29:0] A, input wire logic [24:0] D, input wire logic [17:0] B,
  input wire logic [47:0] C, input wire logic [29:0] ACIN, input wire logic [17:0] BCIN,
  input wire logic [47:0] PCIN, input wire logic CARRYCASCIN, input wire logic MULTSIGNIN,
  input wire logic [3:0] ALUMODE, input wire logic CARRYIN, input wire logic [2:0] CARRYINSEL,
  input wire logic [4:0] INMODE, input wire logic [6:0] OPMODE, input wire logic CLK,
  input wire logic CEA1, CEA2, CEAD, CEALUMODE, CEB1, CEB2, CEC, CECARRYIN,
  input wire logic CECTRL, CED, CEINMODE, CEM, CEP,
  input wire logic RSTA, RSTB, RSTC, RSTD, RSTM, RSTP, RSTCTRL, RSTINMODE,
  input wire logic RSTALUMODE, RSTALLCARRYIN,
  output wire [47:0] P, output wire [47:0] PCOUT
);
  reg [29:0] a_q; reg [24:0] d_q; reg [17:0] b_q;
  reg signed [42:0] product_q;
  reg signed [47:0] p_q;
  logic [29:0] a_value;
  logic [24:0] d_value;
  logic [17:0] b_value;
  logic signed [24:0] preadd;
  logic signed [24:0] a_gated, d_gated;
  logic signed [42:0] product_comb;
  logic signed [42:0] product;
  logic signed [47:0] result_value;
  // ZLANG_* widths are descriptive metadata only. Functional behavior uses
  // the physical ports: narrowing here would conceal broken sign extension.
  always @(posedge CLK) begin
    if (RSTA) a_q <= 0; else if (CEA1) a_q <= A;
    if (RSTD) d_q <= 0; else if (CED) d_q <= D;
    if (RSTB) b_q <= 0; else if (CEB1) b_q <= B;
  end
  assign a_value = AREG == 0 ? A : a_q;
  assign d_value = DREG == 0 ? D : d_q;
  assign b_value = BREG == 0 ? B : b_q;
  assign a_gated = INMODE[1] ? 25'sd0 : $signed(a_value[24:0]);
  assign d_gated = INMODE[2] ? $signed(d_value) : 25'sd0;
  assign preadd = USE_DPORT == "TRUE"
    ? (INMODE[3] ? d_gated - a_gated : d_gated + a_gated)
    : a_gated;
  assign product_comb = $signed(preadd) * $signed(b_value);
  always @(posedge CLK) begin
    if (RSTM) product_q <= 0; else if (CEM) product_q <= product_comb;
  end
  assign product = MREG == 0 ? product_comb : product_q;
  assign result_value = ALUMODE == 4'b0011
    ? $signed(PCIN) - 48'($signed(product))
    : (ALUMODE == 4'b0001 && CARRYIN)
      ? 48'($signed(product)) - $signed(PCIN)
      : (OPMODE == 7'b0000101 ? 48'sd0 : $signed(PCIN)) + 48'($signed(product));
  always @(posedge CLK) begin
    if (RSTP) p_q <= 0; else if (CEP) p_q <= result_value;
  end
  assign P = PREG == 0 ? result_value : p_q;
  assign PCOUT = P;
endmodule'''


def _emit_project_memory(module, mapping):
    """Render the selected physical macro for one typed 1RW root memory."""
    from zlang.backend.external import MAPPED_MEMORY_INSTANCE_NAME, validate_direct_memory_model
    validate_direct_memory_model(module)
    memory = module.memories[0]
    port = memory.ports[0]
    domain = module.clock_domains[0]
    pins = dict(mapping.port_map)
    wire = sv_rendering._identifier(memory.name) + "_" + sv_rendering._identifier(port.name) + "_read_data"
    with emission_scope(module.name):
        boundary = sv_boundary._build_top_boundary_plan(module)
        with top_boundary_scope(boundary):
            values = {"clk": sv_rendering._identifier(domain.clock), "rst": sv_rendering._identifier(domain.reset),
                      "read_enable": sv_expression._expression(port.read_enable),
                      "write_enable": sv_expression._expression(port.write_enable),
                      "address": sv_expression._expression(port.address),
                      "write_data": sv_expression._expression(port.write_data), "read_data": wire}
            if port.write_mask is not None:
                values["write_mask"] = sv_expression._expression(port.write_mask)
            lines = [f"  logic [{memory.element_type.width - 1}:0] {wire};"]
            connections = ",\n    ".join(f".{pins[name]}({values[name]})" for name in values)
            lines.append(f"  {mapping.physical_module_name} {MAPPED_MEMORY_INSTANCE_NAME} (\n    {connections}\n  );")
            sv_storage._append_storage_assignments(module, lines, {memory.name})
            body = sv_module_rendering._named_module(module.name, sv_boundary._physical_port_declarations(module), lines, typed_module=module)
    return "`default_nettype none\n" + mapping.source_text + "\n" + body + "`default_nettype wire\n"


def emit_target_artifact(
    module: ir_module.Module,
    graph: ImplementationGraph,
    *,
    simulation_model: bool = False,
    selected_ir_identity: str | None = None,
    external_mappings=(),
):
    if not graph.is_generic and graph.realization_backend != "direct_systemverilog":
        raise sv_emitter.SystemVerilogEmissionError(
            "direct SystemVerilog cannot publish an implementation graph realized "
            f"by '{graph.realization_backend}'"
        )
    if (
        external_mappings
        and not graph.is_generic
        and graph.architecture_template_identity not in {"project.mapped_modules.v1", "project.mapped_memory.v1"}
    ):
        raise sv_emitter.SystemVerilogEmissionError(
            "physical external mappings cannot be combined with this target architecture"
        )
    if graph.architecture_template_identity in {"project.mapped_modules.v1", "project.mapped_memory.v1"}:
        from zlang.backend.external import ordinary_mapping_resources
        from zlang.target_mapping_selection import generic_implementation_graph

        if (
            graph.semantic_region_identity
            != generic_implementation_graph(module).semantic_region_identity
        ):
            raise sv_emitter.SystemVerilogEmissionError(
                "project mapping graph has stale semantic region"
            )
        if graph.resources != ordinary_mapping_resources(module, external_mappings):
            raise sv_emitter.SystemVerilogEmissionError(
                "project mapping graph has stale physical ports or instances"
            )
        expected = {
            dict(node.configuration).get("model_identity") for node in graph.resources
        }
        actual = {
            item.logical_extern_identity
            for item in external_mappings
            if item.model_name is not None
        }
        if expected != actual:
            raise sv_emitter.SystemVerilogEmissionError(
                "project mapping graph and physical bindings differ"
            )
        for node in graph.resources:
            config = dict(node.configuration)
            mapping = next(
                item
                for item in external_mappings
                if item.logical_extern_identity == config["model_identity"]
            )
            if (
                config["source_sha256"] != mapping.source_sha256
                or config["physical_module"] != mapping.physical_module_name
            ):
                raise sv_emitter.SystemVerilogEmissionError(
                    "project mapping graph has stale physical source"
                )
            if tuple(
                (item.resource_port, item.semantic_identity)
                for item in node.semantic_mappings
            ) != tuple(
                (physical, "port:" + logical) for logical, physical in mapping.port_map
            ):
                raise sv_emitter.SystemVerilogEmissionError(
                    "project mapping graph has stale physical ports"
                )
        if graph.architecture_template_identity == "project.mapped_memory.v1":
            if len(external_mappings) != 1 or external_mappings[0].operation != "memory":
                raise sv_emitter.SystemVerilogEmissionError("direct memory mapping requires one physical memory")
            text = _emit_project_memory(module, external_mappings[0])
            base = backend_manifest.publish_artifact(module, text, backend="direct_systemverilog",
                selected_ir_identity=selected_ir_identity or graph.identity,
                companions=collect_rom_companions(module))
        else:
            base = sv_emitter.emit_artifact(
                module,
                selected_ir_identity=selected_ir_identity or graph.identity,
                external_mappings=external_mappings,
            )
    elif graph.is_generic:
        base = sv_emitter.emit_artifact(
            module,
            selected_ir_identity=selected_ir_identity or graph.identity,
        )
    else:
        text = emit_target(module, graph, simulation_model=simulation_model)
        base = backend_manifest.publish_artifact(
            module,
            text,
            backend="direct_systemverilog",
            selected_ir_identity=selected_ir_identity or graph.identity,
            companions=collect_rom_companions(module),
        )
    counts = Counter(item.resource_definition_identity for item in graph.resources)
    emitted_counts = counts
    if graph.architecture_template_identity in {"project.mapped_modules.v1", "project.mapped_memory.v1"}:
        emitted_counts = Counter(
            dict(node.configuration)["physical_module"] for node in graph.resources
        )
    elif graph.resources and all(
        dict(n.configuration).get("realization") == "dsp_plus_fabric"
        for n in graph.resources
    ):
        _, _, definitions = load_target(graph.target_identity)
        primitives = {
            r.identity: next(
                b.primitive for b in r.physical_bindings if b.emitter in DSP_BINDINGS
            )
            for r in definitions
            if any(b.emitter in DSP_BINDINGS for b in r.physical_bindings)
        }
        emitted_counts = Counter(dict(n.configuration).get("native_primitive", primitives[n.resource_definition_identity]) for n in graph.resources)
    elif graph.resources and graph.physical_binding_identities and all(any(b in identity for b in BRAM_BINDINGS)
                                 for identity in graph.physical_binding_identities):
        # The SV product contains a typed RAM array, not an explicit hard cell.
        # Actual mapped BRAM counts belong to executed synthesis evidence.
        emitted_counts = Counter({"inferred_memory_array": len(graph.resources)})
    timing = graph.timing_dag
    selected_cost = dict(
        (name, (value, source)) for name, value, source in graph.selected_cost
    )
    implementation = backend_manifest.ImplementationManifest(
        graph.identity, graph.semantic_region_identity,
        graph.architecture_template_identity, graph.target_identity,
        graph.target_hash, graph.resource_definition_hashes,
        tuple(backend_manifest.ImplementationResourceManifest(
            item.identity, item.resource_definition_identity, item.operation,
            item.configuration,
            tuple((mapping.resource_port, mapping.semantic_identity)
                  for mapping in item.semantic_mappings),
            next((mapping.expression.origin
                  for mapping in item.semantic_mappings
                  if mapping.expression is not None and mapping.expression.origin is not None), None),
        ) for item in graph.resources),
        tuple(backend_manifest.ImplementationEdgeManifest(
            item.identity, item.kind, item.source_instance, item.source_port,
            item.destination_instance, item.destination_port, item.width,
            item.placement_relation, item.latency, item.fabric_fallback,
        ) for item in graph.dedicated_edges),
        graph.latency, graph.initiation_interval, tuple(sorted(counts.items())),
        base.artifact_hash,
        graph.target_family_identity, graph.architecture_template_hash,
        graph.target_dependency_hashes, graph.architecture_dependency_hashes,
        graph.selection_policy,
        graph.target_part,
        graph.pipeline_configuration_identity,
        graph.active_pipeline_sites,
        graph.physical_binding_identities,
        tuple(sorted(emitted_counts.items())) if not graph.is_generic else (),
        (),
        tuple(
            (name, str(source)) for name, (_, source) in selected_cost.items()
            if name in {"fmax_est", "lut", "ff", "dsp", "bram"}
        ),
        graph.policy_requirements,
        graph.objective,
        graph.selected_cost,
        timing.identity if timing else None,
        tuple(
            (item.identity, item.kind, item.implementation_node_identity,
             item.latency, item.estimated_delay_ps)
            for item in (timing.nodes if timing else ())
        ),
        tuple(
            (item.identity, item.kind, item.source_node, item.destination_node,
             item.latency, item.estimated_delay_ps, item.dedicated_edge_identity)
            for item in (timing.edges if timing else ())
        ),
        tuple(
            (item.identity, item.node_identity, item.kind, item.cycles,
             item.resource_instance_identity, item.pipeline_site_identity)
            for item in (timing.cuts if timing else ())
        ),
        tuple(
            (item.identity, item.source_node, item.destination_node, item.cycles,
             item.width, item.ff_cost)
            for item in (timing.alignment_delays if timing else ())
        ),
        tuple(
            (item.identity, item.source_node, item.destination_node, item.cycles,
             item.width, item.ff_cost)
            for item in (timing.compensation_delays if timing else ())
        ),
        graph.evidence_identity,
        graph.realization_backend,
        graph.latency_knowledge,
        (
            graph.scheduled_value_graph.identity
            if graph.scheduled_value_graph is not None
            else None
        ),
    )
    return replace(
        base,
        manifest_version=max(
            base.manifest_version, backend_manifest.IMPLEMENTATION_MANIFEST_VERSION
        ),
        implementation=implementation,
    )


__all__ = ["emit_target", "emit_target_artifact"]

# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Viacheslav Vinogradov
"""Compiler-owned direct connection lowering and protocol-cycle validation."""

from __future__ import annotations

from collections.abc import Iterable

from zlang.ir import expressions as ir_expr
from zlang.ir import module as ir_module
from zlang.ir import interfaces as ir_interfaces
from zlang.ir.static_projection import StaticView, static_parts, static_view
from zlang.ir.traversal import expression_children
from zlang.ir.types import BitType
from zlang.source import SourceOrigin

from .connection_endpoints import endpoint_reference, endpoint_signal_name
from .errors import SemanticError
from .module_validation import reject_dependency_cycles


def render_assignment_target(
    target: ir_module.Port | ir_module.RequestResponseInterface,
    signal: ir_interfaces.InterfaceSignal | None,
    channel: ir_interfaces.RequestResponseChannel | None = None,
) -> str:
    if channel is not None and signal is not None:
        return f"{target.name}.{channel.value}.{signal.value}"
    return target.name if signal is None else f"{target.name}.{signal.value}"

class ConnectionAnalyzer:
    """Lower one compiler-resolved direct protocol connection."""

    @staticmethod
    def expand_direct(
        connection: ir_module.Connection,
    ) -> tuple[ir_module.Assignment, ...]:
        source = connection.source
        destination = connection.destination
        if source.protocol is ir_interfaces.InterfaceProtocol.WIRE:
            return (
                ir_module.Assignment(
                    destination,
                    ir_expr.InputRef(source.name, source.type),
                ),
            )
        if source.protocol is ir_interfaces.InterfaceProtocol.READY_VALID:
            return (
                ir_module.Assignment(
                    destination,
                    ir_expr.ReadyValidRef(
                        source.name, ir_interfaces.ReadyValidSignal.PAYLOAD, source.type
                    ),
                    ir_interfaces.ReadyValidSignal.PAYLOAD,
                ),
                ir_module.Assignment(
                    destination,
                    ir_expr.ReadyValidRef(
                        source.name, ir_interfaces.ReadyValidSignal.VALID, BitType()
                    ),
                    ir_interfaces.ReadyValidSignal.VALID,
                ),
                ir_module.Assignment(
                    source,
                    ir_expr.ReadyValidRef(
                        destination.name, ir_interfaces.ReadyValidSignal.READY, BitType()
                    ),
                    ir_interfaces.ReadyValidSignal.READY,
                ),
            )
        return (
            ir_module.Assignment(
                destination,
                ir_expr.CreditRef(source.name, ir_interfaces.CreditSignal.PAYLOAD, source.type),
                ir_interfaces.CreditSignal.PAYLOAD,
            ),
            ir_module.Assignment(
                destination,
                ir_expr.CreditRef(source.name, ir_interfaces.CreditSignal.SEND, BitType()),
                ir_interfaces.CreditSignal.SEND,
            ),
            ir_module.Assignment(
                source,
                ir_expr.CreditRef(destination.name, ir_interfaces.CreditSignal.RETURN, BitType()),
                ir_interfaces.CreditSignal.RETURN,
            ),
        )

    @staticmethod
    def output_keys(
        connection: ir_module.Connection,
    ) -> tuple[tuple[str, None, ir_interfaces.InterfaceSignal | None], ...]:
        """Return every externally visible field owned by a connection."""

        source = connection.source
        destination = connection.destination
        if source.protocol is ir_interfaces.InterfaceProtocol.WIRE:
            return ((destination.name, None, None),)
        if source.protocol is ir_interfaces.InterfaceProtocol.READY_VALID:
            source_signal: ir_interfaces.InterfaceSignal = ir_interfaces.ReadyValidSignal.READY
        else:
            source_signal = ir_interfaces.CreditSignal.RETURN
        if destination.protocol is ir_interfaces.InterfaceProtocol.READY_VALID:
            destination_signals: tuple[ir_interfaces.InterfaceSignal, ...] = (
                ir_interfaces.ReadyValidSignal.PAYLOAD,
                ir_interfaces.ReadyValidSignal.VALID,
            )
        else:
            destination_signals = (ir_interfaces.CreditSignal.PAYLOAD, ir_interfaces.CreditSignal.SEND)
        return (
            (source.name, None, source_signal),
            *((destination.name, None, signal) for signal in destination_signals),
        )


class OutputConnectivityValidator:
    """Require every public output field to have one authoritative driver."""

    def validate(
        self,
        outputs: dict[str, ir_module.Port],
        protocols: dict[str, ir_module.Port],
        request_responses: tuple[ir_module.RequestResponseInterface, ...],
        assigned: set[
            tuple[
                str,
                ir_interfaces.RequestResponseChannel | None,
                ir_interfaces.InterfaceSignal | None,
            ]
        ],
        origins: dict[str, SourceOrigin | None],
    ) -> None:
        required: list[
            tuple[
                ir_module.Port | ir_module.RequestResponseInterface,
                ir_interfaces.RequestResponseChannel | None,
                ir_interfaces.InterfaceSignal | None,
            ]
        ] = [(port, None, None) for port in outputs.values()]
        for port in protocols.values():
            required.extend(self._protocol_outputs(port))
        for interface in request_responses:
            required.extend(self._request_response_outputs(interface))
        missing = next(
            (
                item for item in required
                if (item[0].name, item[1], item[2]) not in assigned
            ),
            None,
        )
        if missing is None:
            return
        target, channel, signal = missing
        raise SemanticError(
            f"output '{render_assignment_target(target, signal, channel)}' "
            "has no assignment",
            primary=origins.get(target.name),
        )

    @staticmethod
    def _protocol_outputs(
        port: ir_module.Port,
    ) -> tuple[
        tuple[ir_module.Port, None, ir_interfaces.InterfaceSignal], ...
    ]:
        if port.protocol is ir_interfaces.InterfaceProtocol.READY_VALID:
            signals = (
                (ir_interfaces.ReadyValidSignal.READY,)
                if port.direction is ir_module.PortDirection.INPUT
                else (
                    ir_interfaces.ReadyValidSignal.PAYLOAD,
                    ir_interfaces.ReadyValidSignal.VALID,
                )
            )
        elif port.protocol is ir_interfaces.InterfaceProtocol.PACKET:
            signals = (
                (ir_interfaces.PacketSignal.READY,)
                if port.direction is ir_module.PortDirection.INPUT
                else (
                    ir_interfaces.PacketSignal.PAYLOAD,
                    ir_interfaces.PacketSignal.VALID,
                    ir_interfaces.PacketSignal.LAST,
                )
            )
        elif port.protocol is ir_interfaces.InterfaceProtocol.CREDIT:
            signals = (
                (ir_interfaces.CreditSignal.RETURN,)
                if port.direction is ir_module.PortDirection.INPUT
                else (
                    ir_interfaces.CreditSignal.PAYLOAD,
                    ir_interfaces.CreditSignal.SEND,
                )
            )
        else:
            signals = (
                (
                    ir_interfaces.VirtualChannelCreditSignal.RETURN,
                    ir_interfaces.VirtualChannelCreditSignal.RETURN_VC,
                )
                if port.direction is ir_module.PortDirection.INPUT
                else (
                    ir_interfaces.VirtualChannelCreditSignal.PAYLOAD,
                    ir_interfaces.VirtualChannelCreditSignal.VC,
                    ir_interfaces.VirtualChannelCreditSignal.SEND,
                )
            )
        return tuple((port, None, signal) for signal in signals)

    @staticmethod
    def _request_response_outputs(
        interface: ir_module.RequestResponseInterface,
    ) -> tuple[
        tuple[
            ir_module.RequestResponseInterface,
            ir_interfaces.RequestResponseChannel,
            ir_interfaces.ReadyValidSignal,
        ], ...
    ]:
        request = ir_interfaces.RequestResponseChannel.REQUEST
        response = ir_interfaces.RequestResponseChannel.RESPONSE
        if interface.role is ir_interfaces.RequestResponseRole.REQUESTER:
            fields = (
                (request, ir_interfaces.ReadyValidSignal.PAYLOAD),
                (request, ir_interfaces.ReadyValidSignal.VALID),
                (response, ir_interfaces.ReadyValidSignal.READY),
            )
        else:
            fields = (
                (request, ir_interfaces.ReadyValidSignal.READY),
                (response, ir_interfaces.ReadyValidSignal.PAYLOAD),
                (response, ir_interfaces.ReadyValidSignal.VALID),
            )
        return tuple((interface, channel, signal) for channel, signal in fields)

_ProtocolField = tuple[str, ir_interfaces.RequestResponseChannel | None, ir_interfaces.InterfaceSignal]
_ProtocolRead = tuple[_ProtocolField, tuple[int, ...]]


class ProtocolDependencyValidator:
    """Reject current-cycle cycles between driven protocol fields."""

    def validate(
        self,
        assignments: tuple[ir_module.Assignment, ...],
        locals_: Iterable[ir_module.LocalValue] = (),
    ) -> None:
        driven: dict[_ProtocolField, ir_module.Assignment] = {
            (assignment.target.name, assignment.channel, assignment.signal): assignment
            for assignment in assignments
            if assignment.signal is not None
        }
        local_values = {local.name: local.expression for local in locals_}

        def render_read(read: _ProtocolRead) -> str:
            (name, channel, signal), bits = read
            qualified = f"{name}.{channel.value}" if channel is not None else name
            view = f"[{bits[0]}:{bits[1]}]" if bits else ""
            return f"{qualified}.{signal.value}{view}"

        # A demanded part of a protocol payload may have fewer dependencies
        # than the whole field. Discover that range only if some driver reads it.
        pending: dict[_ProtocolRead, None] = dict.fromkeys(
            (target, ()) for target in driven
        )
        dependencies: dict[_ProtocolRead, tuple[_ProtocolRead, ...]] = {}
        while pending:
            read = next(iter(pending))
            del pending[read]
            field, bits = read
            value = driven[field].expression
            reads = tuple(sorted(
                (item for item in self._dependencies(value, bits, local_values) if item[0] in driven),
                key=render_read,
            ))
            dependencies[read] = reads
            for item in reads:
                if item not in dependencies:
                    pending[item] = None

        def describe_interface_cycle(cycle: tuple[_ProtocolRead, ...]) -> str:
            protocols = {
                "request_response" if channel is not None else type(signal)
                for (_, channel, signal), _ in cycle
            }
            if protocols == {ir_interfaces.ReadyValidSignal}:
                return "ready/valid"
            if protocols == {ir_interfaces.CreditSignal}:
                return "credit"
            if protocols == {"request_response"}:
                return "request/response"
            return "interface"

        reject_dependency_cycles(
            dependencies,
            render_node=render_read,
            description=describe_interface_cycle,
            stable_sort=False,
            origin=lambda cycle: driven[cycle[-2][0]].expression.origin,
        )

    def _dependencies(
        self,
        expression: ir_expr.Expression,
        bits: tuple[int, ...],
        locals_: dict[str, ir_expr.Expression],
    ) -> set[_ProtocolRead]:
        dependencies: set[_ProtocolRead] = set()
        stack = [(expression, bits)]
        seen: dict[tuple[int, tuple[int, ...]], ir_expr.Expression] = {}
        while stack:
            current, bits = stack.pop()
            key = (id(current), bits)
            if key in seen:
                continue
            seen[key] = current
            if isinstance(current, (ir_expr.Delay, ir_expr.Pipeline, ir_expr.RegisterRef)):
                continue
            selected = (
                StaticView(current, *bits) if bits else static_view(current)
            )
            if selected is not None:
                parts = tuple(static_parts(selected, locals_))
                # Stop at bit-mixing operators and protocol references.
                if len(parts) != 1 or parts[0].expression is not current:
                    stack.extend(
                        (value, () if lsb == 0 and msb == value.type.width - 1 else (msb, lsb))
                        for value, msb, lsb in reversed(parts)
                    )
                    continue
            if isinstance(current, ir_expr.InputRef) and current.name in locals_:
                stack.append((locals_[current.name], bits))
                continue
            if isinstance(current, ir_expr.ReadyValidRef):
                signals = (
                    (ir_interfaces.ReadyValidSignal.VALID, ir_interfaces.ReadyValidSignal.READY)
                    if current.signal is ir_interfaces.ReadyValidSignal.TRANSFER
                    else (current.signal,)
                )
                dependencies.update(
                    ((current.interface, None, signal), bits) for signal in signals
                )
                continue
            if isinstance(current, ir_expr.CreditRef):
                signal = (
                    ir_interfaces.CreditSignal.SEND
                    if current.signal is ir_interfaces.CreditSignal.TRANSFER
                    else current.signal
                )
                dependencies.add(((current.interface, None, signal), bits))
                continue
            if isinstance(current, ir_expr.PacketRef):
                signals = (
                    (ir_interfaces.PacketSignal.VALID, ir_interfaces.PacketSignal.READY)
                    if current.signal is ir_interfaces.PacketSignal.TRANSFER
                    else (current.signal,)
                )
                dependencies.update(
                    ((current.interface, None, signal), bits) for signal in signals
                )
                continue
            if isinstance(current, ir_expr.VirtualChannelCreditRef):
                signal = (
                    ir_interfaces.VirtualChannelCreditSignal.SEND
                    if current.signal is ir_interfaces.VirtualChannelCreditSignal.TRANSFER
                    else current.signal
                )
                dependencies.add(((current.interface, None, signal), bits))
                continue
            if isinstance(current, ir_expr.RequestResponseRef):
                signals = (
                    (ir_interfaces.ReadyValidSignal.VALID, ir_interfaces.ReadyValidSignal.READY)
                    if current.signal is ir_interfaces.ReadyValidSignal.TRANSFER
                    else (current.signal,)
                )
                dependencies.update(
                    ((current.interface, current.channel, signal), bits) for signal in signals
                )
                continue

            if isinstance(current, ir_expr.FunctionalRegion):
                children = (
                    *(value for table in current.tables for value in table.values),
                    *(value for _, value in current.captures),
                )
            elif isinstance(current, ir_expr.Dot):
                children = (current.left, current.right)
            elif isinstance(current, ir_expr.Reduce):
                children = (current.collection,)
            else:
                children = expression_children(current)
            stack.extend((child, ()) for child in reversed(children))
        return dependencies


def hierarchy_connection_drivers(
    module_name: str,
    connections: tuple[ir_module.Connection, ...],
    hierarchical_connections: tuple[ir_module.HierarchicalConnection, ...],
    request_response_connections: tuple[ir_module.RequestResponseConnection, ...],
) -> tuple[
    dict[str, tuple[ir_expr.Expression, ...]],
    tuple[ir_module.InstancePortBinding, ...],
]:
    """Project exact physical link dependencies for the hierarchy cycle graph."""
    signals: dict[str, tuple[ir_expr.Expression, ...]] = {}
    bindings: list[ir_module.InstancePortBinding] = []
    ready = ir_interfaces.ReadyValidSignal.READY

    for connection in connections:
        if (
            connection.buffer_depth
            and not connection.adapter and not connection.crossing
            and connection.source.protocol is ir_interfaces.InterfaceProtocol.READY_VALID
            and connection.destination.protocol is ir_interfaces.InterfaceProtocol.READY_VALID
        ):
            # Simple RV buffers admit a replacement when the full head retires.
            signals[ir_interfaces.ready_valid_field_name(connection.source.name, ready)] = (
                ir_expr.ReadyValidRef(connection.destination.name, ready, BitType()),
            )

    def drive(
        destination: ir_module.ProtocolEndpoint,
        signal: ir_interfaces.ReadyValidSignal | None,
        dependencies: tuple[ir_expr.Expression, ...],
    ) -> None:
        leaf = endpoint_signal_name(destination, signal, destination.channel)
        if destination.owner == module_name:
            signals[leaf] = dependencies
        else:
            # Admission is the conjunction of the signal and any live
            # permission terms. Stateful qualifiers cannot close this graph.
            value, *admission = dependencies
            for condition in admission:
                value = ir_expr.Binary(
                    ir_expr.BinaryOperator.BIT_AND, value, condition, BitType(), BitType(),
                )
            bindings.append(ir_module.InstancePortBinding(destination.owner, leaf, value))

    def route(
        source: ir_module.ProtocolEndpoint,
        destination: ir_module.ProtocolEndpoint,
        signal: ir_interfaces.ReadyValidSignal | None,
        admission: tuple[ir_expr.Expression, ...] = (),
    ) -> None:
        drive(destination, signal, (endpoint_reference(module_name, source, signal, source.channel), *admission))

    for edge in hierarchical_connections:
        if (
            edge.source.protocol is edge.destination.protocol is ir_interfaces.InterfaceProtocol.WIRE
            and not (edge.buffer_depth or edge.adapter or edge.crossing)
        ):
            route(edge.source, edge.destination, None)
            continue
        if (
            edge.source.protocol is not ir_interfaces.InterfaceProtocol.READY_VALID
            or edge.destination.protocol is not ir_interfaces.InterfaceProtocol.READY_VALID
            or edge.source.channel is not None or edge.destination.channel is not None
            or edge.request_buffer_depth or edge.response_buffer_depth
            or edge.adapter or edge.crossing
        ):
            # RR buffers use conservative admission; CDC also cuts dependencies.
            continue
        if not edge.buffer_depth:
            route(edge.source, edge.destination, ir_interfaces.ReadyValidSignal.PAYLOAD)
            route(edge.source, edge.destination, ir_interfaces.ReadyValidSignal.VALID)
        route(edge.destination, edge.source, ready)
    payload = ir_interfaces.ReadyValidSignal.PAYLOAD
    valid = ir_interfaces.ReadyValidSignal.VALID
    for connection in request_response_connections:
        request, response = connection.request, connection.response
        # The tracked count is state. An unbuffered request can also open
        # the response admission on the very edge it transfers. With a
        # buffered request the live part of that transfer is sink ready.
        request_transfer = (endpoint_reference(module_name, request.destination, ready, request.destination.channel),)
        if not request.request_buffer_depth:
            route(request.source, request.destination, payload)
            route(request.source, request.destination, valid)
            route(request.destination, request.source, ready)
            request_transfer += (endpoint_reference(module_name, request.source, valid, request.source.channel),)
        if response.response_buffer_depth:
            # Conservative upstream ready and payload come from the FIFO.
            drive(response.destination, valid, request_transfer)
        else:
            route(response.source, response.destination, payload)
            route(response.source, response.destination, valid, request_transfer)
            route(response.destination, response.source, ready, request_transfer)
    return signals, tuple(bindings)

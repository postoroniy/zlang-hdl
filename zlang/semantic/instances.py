# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Viacheslav Vinogradov
"""Compiler-owned module-instance specialization and signature preparation."""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass, replace
import hashlib
from typing import Any

from zlang.diagnostics import diagnostic_source
from zlang.analysis_needs import AnalysisNeeds
from zlang.ast import nodes as ast
from zlang.ir import cdc as ir_cdc
from zlang.ir import csr as ir_csr
from zlang.ir import expressions as ir_expr
from zlang.ir import interfaces as ir_interfaces
from zlang.ir import hierarchy as ir_hierarchy
from zlang.ir import module as ir_module
from zlang.ir import types as ir_types
from zlang.ir.expression_arena import SemanticExpressionArena
from zlang.ir.constants import ConstantExpressionError, constant_runtime_value
from zlang.ir.signed_reductions import expression_semantic_identity
from zlang.source import SourceOrigin

from . import callables as semantic_callables
from . import compile_time_evaluation
from . import context as semantic_context
from . import hierarchy as semantic_hierarchy
from . import module_interfaces
from . import module_pipeline
from .errors import SemanticError
from . import instance_outputs
from . import expression_support
from . import observations as semantic_observations
from . import type_resolution
from .imports import dependency_identity_for_source
from .recursive_analysis import RecursiveModuleAnalyzer


_HIERARCHY_ANALYZER = semantic_hierarchy.HierarchyAnalyzer()


InstanceSpecialization = tuple[
    dict[str, int | str],
    dict[str, ir_types.HardwareType],
    dict[str, ir_expr.Expression],
    dict[str, semantic_callables.StaticCallableBinding],
    tuple[ast.ModuleParameter, ...],
    tuple[ir_module.Specialization, ...],
]


class _PendingInputType(Exception):
    """An active child specialization has not inferred this output type yet."""


class _InferenceTypeFacts(dict):
    """Cache only facts requested by ordinary typing in one isolated probe."""

    def __init__(self, initial, resolve):
        super().__init__(initial)
        self._resolve = resolve

    def get(self, key, default=None):
        if not dict.__contains__(self, key):
            value = self._resolve(key)
            if value is not None:
                self[key] = value
        return super().get(key, default)


class _InferenceArrayLengths(_InferenceTypeFacts):
    """Resolve an existing array declaration before ordinary field typing."""

    def __contains__(self, key):
        return self.get(key) is not None


@dataclass(frozen=True)
class InstanceAnalysisContext:
    """Inputs shared by instance specialization and signature predeclaration."""

    module: ast.Module
    expression_context: semantic_context.ExpressionContext
    type_resolver: Any
    value_symbols: dict[str, object]
    symbols: dict[str, ir_module.Port]
    resource_symbols: dict[str, ir_module.Port]
    request_response_symbols: dict[str, ir_module.Port]
    clock_domains: tuple[ir_cdc.ClockDomain, ...]
    clock: str | None
    reset: str | None
    enum_identity_namespace: str | None
    source_unit: str | None
    source_digest: str | None


class InstanceSpecializer:
    """Own child declaration inheritance and specialization-local caches."""

    def __init__(self, context: InstanceAnalysisContext) -> None:
        self.context = context
        self.known_modules = {
            item.name: item for item in context.module.submodules
        }
        self.known_modules[context.module.name] = context.module
        self.constant_locals: dict[str, ir_module.LocalValue] = {}
        self._constant_stack: set[str] = set()
        self._local_declarations = {
            item.target: item
            for item in context.module.assignments
            if "." not in item.target
            and item.target not in context.symbols
            and item.target not in context.resource_symbols
            and item.target not in context.request_response_symbols
        }
        self._specializations: dict[int, InstanceSpecialization] = {}
        self._instance_declarations = {
            item.name: item for item in context.module.instances
        }
        self._inference_arguments: dict[
            int, tuple[dict[str, int | str], dict[str, ir_types.HardwareType]]
        ] = {}

    @staticmethod
    def _inherit_named_declarations(
        local: tuple[object, ...], inherited: tuple[object, ...]
    ) -> tuple[object, ...]:
        names = {getattr(item, "name") for item in local}
        return tuple(
            (*local, *(item for item in inherited if getattr(item, "name") not in names))
        )

    def child_declaration(self, module_name: str) -> ast.Module:
        parent = self.context.module
        child = self.known_modules[module_name]
        inherit = self._inherit_named_declarations
        child = replace(
            child,
            type_aliases=inherit(child.type_aliases, parent.type_aliases),
            structs=inherit(child.structs, parent.structs),
            enums=inherit(child.enums, parent.enums),
            tagged_unions=inherit(child.tagged_unions, parent.tagged_unions),
            protocols=inherit(child.protocols, parent.protocols),
            module_interfaces=inherit(
                child.module_interfaces, parent.module_interfaces
            ),
            functions=inherit(child.functions, parent.functions),
            operators=child.operators or parent.operators,
            equivalences=parent.equivalences,
            submodules=parent.submodules,
        )
        if child.conforms_to is None:
            return child
        declaration = next(
            (
                item
                for item in child.module_interfaces
                if item.name == child.conforms_to.name
            ),
            None,
        )
        if declaration is None:
            return child
        if child.external_model is not None and declaration.parameters:
            raise SemanticError(
                f"external module '{child.name}' requires a non-parameterized "
                "named interface in this first slice",
                code="ZL-EXTERN-UNSUPPORTED",
            )
        return module_interfaces.inherit_applied_interface_surface(
            child, declaration
        )

    def specialized_child(
        self,
        declaration: ast.InstanceDecl,
        specialized_parameters: tuple[ast.ModuleParameter, ...],
    ) -> ast.Module:
        return replace(
            self.child_declaration(declaration.module),
            parameters=specialized_parameters,
        )

    def resolve_parent_constant(self, name: str) -> ir_expr.Expression:
        context = self.context
        expression_context = context.expression_context
        inherited = expression_context.scope.compile_time_constants.get(name)
        if inherited is not None:
            return inherited
        cached = self.constant_locals.get(name)
        if cached is not None:
            return cached.expression
        declaration = self._local_declarations.get(name)
        if declaration is None:
            raise SemanticError(
                f"compile-time constant argument '{name}' is not a module-local value"
            )
        if name in self._constant_stack:
            raise SemanticError(
                f"compile-time constant dependency cycle contains '{name}'"
            )
        self._constant_stack.add(name)
        try:
            dependencies: set[str] = set()

            def collect(value: object) -> None:
                if isinstance(value, ast.NameExpr):
                    dependencies.add(value.name)
                elif isinstance(value, tuple):
                    for item in value:
                        collect(item)
                elif is_dataclass(value) and not isinstance(value, type):
                    for item in fields(value):
                        if item.name != "origin":
                            collect(getattr(value, item.name))

            collect(declaration.expression)
            for dependency in sorted(dependencies):
                if dependency in self._local_declarations:
                    self.resolve_parent_constant(dependency)
            constant_symbols = {
                **context.value_symbols,
                **self.constant_locals,
            }
            expected_type = (
                context.type_resolver.resolve(declaration.type_name)
                if declaration.type_name is not None
                else None
            )
            value = (
                expression_context.expressions.check_typed_boundary(
                    declaration.expression,
                    constant_symbols,
                    expected_type,
                    expression_context,
                )
                if expected_type is not None
                else expression_context.expressions.check(
                    declaration.expression,
                    constant_symbols,
                    None,
                    expression_context,
                )
            )
            semantic_callables._validate_tuple_destructure_assignment(declaration, value)
            value = semantic_callables._expand_analysis_calls(
                value,
                expression_context,
                purpose=f"compile-time local '{name}'",
            )
            compile_time, value_range = expression_support._local_constant_and_range(
                value, expression_context, name=name
            )
            if not compile_time:
                raise SemanticError(
                    f"compile-time constant argument '{name}' depends on runtime hardware"
                )
            try:
                constant_runtime_value(value)
            except ConstantExpressionError as error:
                raise SemanticError(
                    f"compile-time constant argument '{name}' is not fully "
                    f"constant: {error}"
                ) from error
            local = ir_module.LocalValue(
                name,
                value.type,
                value,
                True,
                value_range,
                expression_semantic_identity(value),
            )
            self.constant_locals[name] = local
            context.value_symbols[name] = local
            expression_context.scope.compile_time_constants[name] = value
            return value
        finally:
            self._constant_stack.discard(name)

    def resolve(self, declaration: ast.InstanceDecl) -> InstanceSpecialization:
        cached = self._specializations.get(id(declaration))
        if cached is not None:
            return cached
        if declaration.module not in self.known_modules:
            raise SemanticError(
                f"unknown instantiated module '{declaration.module}'"
            )
        child = self.child_declaration(declaration.module)
        (
            resolved_arguments,
            resolved_type_arguments,
            deferred_arguments,
        ) = self._resolve_explicit_arguments(declaration, child)
        self._inference_arguments[id(declaration)] = (
            resolved_arguments, resolved_type_arguments,
        )
        try:
            self._infer_scalar_arguments(
                declaration, child, resolved_arguments, resolved_type_arguments,
            )
            self._apply_parameter_defaults(
                declaration, child, resolved_arguments, resolved_type_arguments,
            )
            result = self._bind_deferred_arguments(
                child, resolved_arguments, resolved_type_arguments, deferred_arguments,
            )
        finally:
            del self._inference_arguments[id(declaration)]
        self._specializations[id(declaration)] = result
        return result

    def _child_type_resolver(self, child, values, types) -> type_resolution.TypeResolver:
        """Bind signature diagnostics to the child's declaration source."""
        unit = child.source_identity or self.context.source_unit
        digests = self.context.expression_context.environment.source_digests
        digest = child.source_hash or digests.get(unit)
        if digest is None and unit == self.context.source_unit:
            digest = self.context.source_digest
        return type_resolution.TypeResolver(
            child.type_aliases, child.structs, child.enums, child.parameters,
            values, types, self.context.enum_identity_namespace,
            tagged_unions=child.tagged_unions,
            source_unit=unit, source_digest=digest, source_digests=digests,
        )

    def _inference_output_type(
        self, declaration: ast.InstanceDecl, name: str,
    ) -> ir_types.HardwareType:
        """Query one child signature; never publish provisional runtime products."""
        if declaration.module not in self.known_modules:
            raise SemanticError(f"unknown instantiated module '{declaration.module}'")
        arguments = self._inference_arguments.get(id(declaration))
        active = arguments is not None
        child = self.child_declaration(declaration.module)
        if arguments is None:
            result = self.resolve(declaration)
            arguments = result[0], result[1]
        values, types = arguments
        port = next((port for port in child.ports
                     if port.direction is ast.Direction.OUTPUT
                     and name in (port.names or (port.name,))), None)
        if port is None:
            # This probe does not invent fields or primitive-protocol signals.
            raise SemanticError(f"unknown child output '{declaration.name}.{name}'")
        syntax = port.type_name
        if isinstance(syntax, ast.InterfaceTypeName):
            if syntax.kind is not ast.InterfaceKind.WIRE:
                raise SemanticError(f"unknown child output '{declaration.name}.{name}'")
            syntax = syntax.payload_type
        resolver = self._child_type_resolver(
            child, {key: value for key, value in values.items() if isinstance(value, int)}, types,
        )
        try:
            return resolver.resolve(syntax)
        except type_resolution.UnresolvedTypeParameterError:
            if active:
                # Only a partial signature can be deferred. Final declaration,
                # actual-expression and ordinary input errors still propagate.
                raise _PendingInputType from None
            raise

    def _inference_expression_type(self, expression: ast.Expression) -> ir_types.HardwareType:
        """Use ordinary expression typing with isolated, declaration-backed facts."""
        active_locals: set[str] = set()

        def local(name):
            declaration = self._local_declarations.get(name)
            if declaration is None:
                return None
            if name in active_locals:
                raise SemanticError(f"cyclic local type inference contains '{name}'")
            active_locals.add(name)
            try:
                expected = (context.environment.type_resolver.resolve(declaration.type_name)
                            if declaration.type_name is not None else None)
                try:
                    value = (context.expressions.check_typed_boundary(
                        declaration.expression, symbols, expected, context,
                    ) if expected is not None else context.expressions.check(
                        declaration.expression, symbols, None, context,
                    ))
                except _PendingInputType:
                    if expected is None:
                        raise
                    # A declared local type is an exact inference anchor.
                    # Its RHS is still checked by ordinary local validation.
                    value = ir_expr.InputRef(name, expected)
                compile_time, value_range = expression_support._local_constant_and_range(
                    value, context, name=name,
                )
                return ir_module.LocalValue(
                    name, value.type, value, compile_time, value_range,
                    expression_semantic_identity(value),
                )
            finally:
                active_locals.remove(name)

        def array_length(name):
            declaration = self._instance_declarations.get(name)
            if declaration is None or declaration.array_length is None:
                return None
            length = compile_time_evaluation.resolve_range_bound(
                declaration.array_length, context, "instance array",
            )
            if length < 1:
                raise SemanticError("instance array length must be positive")
            return length

        arrays = _InferenceArrayLengths(
            self.context.expression_context.scope.instance_arrays, array_length,
        )

        def output(key):
            owner, name = key
            declaration = self._instance_declarations.get(owner)
            if declaration is not None and declaration.array_length is not None:
                return None  # An array declaration is not a scalar output owner.
            if declaration is None and owner.endswith("]"):
                array, separator, index = owner[:-1].partition("[")
                # The ordinary field checker validates a static index and
                # constructs this physical spelling before querying its type.
                if separator and index.isdecimal():
                    length = arrays.get(array)
                    if length is not None and int(index) < length:
                        declaration = self._instance_declarations.get(array)
            if declaration is None:
                return None
            return self._inference_output_type(declaration, name)

        symbols = _InferenceTypeFacts(self.context.value_symbols, local)
        tooling = self.context.expression_context.services.tooling
        context = self.context.expression_context.with_environment(
            type_resolver=self.context.type_resolver.for_query(),
        ).with_services(
            expression_arena=SemanticExpressionArena(),
            tooling=replace(
                tooling,
                definition_resolutions=[] if tooling.definition_resolutions is not None else None,
                definition_declarations=[] if tooling.definition_declarations is not None else None,
                completion_scopes=[] if tooling.completion_scopes is not None else None,
                signature_help_calls=[] if tooling.signature_help_calls is not None else None,
                definition_targets=dict(tooling.definition_targets),
            ),
        ).with_scope(instance_outputs=_InferenceTypeFacts(
            self.context.expression_context.scope.instance_outputs, output,
        ), instance_arrays=arrays, functional_binder_ordinals=dict(
            self.context.expression_context.scope.functional_binder_ordinals,
        ), next_functional_binder_ordinal=list(
            self.context.expression_context.scope.next_functional_binder_ordinal,
        ), functional_specialization_certificates=list(
            self.context.expression_context.scope.functional_specialization_certificates,
        ))
        # Lazy lookup leaves lexical binders and compile-time branch selection
        # entirely with the existing expression owner; inactive AST is not walked.
        return context.expressions.check(expression, symbols, None, context).type

    def _resolve_explicit_arguments(
        self,
        declaration: ast.InstanceDecl,
        child: ast.Module,
    ) -> tuple[
        dict[str, int | str],
        dict[str, ir_types.HardwareType],
        list[ast.SpecializationArgument],
    ]:
        parameters = child.parameters
        parameter_names = {item.name for item in parameters}
        seen: set[str] = set()
        positional = 0
        resolved: dict[str, int | str] = {}
        types: dict[str, ir_types.HardwareType] = {}
        deferred: list[ast.SpecializationArgument] = []
        for argument in declaration.arguments:
            with diagnostic_source(
                semantic_observations.declaration_origin(
                    argument.origin, "specialization argument", self.context.expression_context
                )
            ):
                key = argument.name
                if key is None:
                    while positional < len(parameters) and parameters[positional].name in seen:
                        positional += 1
                    if positional >= len(parameters):
                        raise SemanticError(
                            f"too many specialization arguments for '{declaration.module}'"
                        )
                    key = parameters[positional].name
                    positional += 1
                if key not in parameter_names:
                    raise SemanticError(f"unknown specialization parameter '{key}'")
                if key in seen:
                    raise SemanticError(
                        f"specialization parameter '{key}' is assigned more than once"
                    )
                seen.add(key)
                parameter = next(item for item in parameters if item.name == key)
                value = argument.value
                if parameter.kind in {"constant", "callable"}:
                    if argument.name is None:
                        raise SemanticError(
                            f"compile-time {parameter.kind} parameter '{key}' of "
                            f"'{declaration.module}' requires a named argument"
                        )
                    deferred.append(argument)
                elif parameter.kind == "type":
                    if isinstance(value, int):
                        raise SemanticError(
                            f"type parameter '{key}' of '{declaration.module}' "
                            "requires a type argument"
                        )
                    syntax = value if isinstance(
                        value, (ast.TypeName, ast.VectorTypeName, ast.TupleTypeName)
                    ) else ast.TypeName(str(value), origin=argument.origin)
                    try:
                        resolved_type = self.context.type_resolver.resolve(syntax)
                    except SemanticError as error:
                        raise SemanticError(
                            f"cannot resolve type argument for parameter '{key}' of "
                            f"'{declaration.module}': {error}",
                            primary=error.primary,
                            notes=error.notes,
                            fixes=error.fixes,
                            machine_fixes=error.machine_fixes,
                            physical_source=error.physical_source,
                        ) from error
                    types[key] = resolved_type
                    resolved[key] = str(resolved_type)
                else:
                    try:
                        resolved[key] = self._resolve_value_argument(declaration, key, value)
                    except SemanticError as error:
                        if error.primary is not None or declaration.origin is None:
                            raise
                        raise SemanticError(
                            str(error),
                            code=error.code,
                            primary=SourceOrigin(
                                argument.origin or declaration.origin,
                                f"instance {declaration.name}",
                                self.context.source_unit,
                                self.context.source_digest,
                            ),
                            notes=error.notes,
                            fixes=error.fixes,
                            machine_fixes=error.machine_fixes,
                        ) from error
        return resolved, types, deferred

    def _resolve_value_argument(
        self,
        declaration: ast.InstanceDecl,
        key: str,
        value: int | str | ast.TypeSyntax,
    ) -> int:
        if isinstance(value, (ast.TypeName, ast.VectorTypeName, ast.TupleTypeName)):
            raise SemanticError(
                f"value parameter '{key}' of '{declaration.module}' cannot "
                "receive a type argument; a compile-time integer is required"
            )
        if isinstance(value, int):
            return value
        text = str(value)
        parent = next(
            (
                item
                for item in self.context.module.parameters
                if item.name == text and item.kind == "value"
            ),
            None,
        )
        if parent is not None and isinstance(parent.default, int):
            return parent.default
        try:
            return self.context.type_resolver._eval_constant_integer(
                text,
                description=f"value parameter '{key}'",
                allow_zero=True,
                allow_negative=True,
            )
        except SemanticError as value_error:
            try:
                self.context.type_resolver.resolve(ast.TypeName(text))
            except SemanticError:
                raise value_error
            raise SemanticError(
                f"value parameter '{key}' of '{declaration.module}' cannot "
                "receive a type argument"
            ) from value_error

    def _infer_scalar_arguments(
        self,
        declaration: ast.InstanceDecl,
        child: ast.Module,
        resolved: dict[str, int | str],
        types: dict[str, ir_types.HardwareType],
    ) -> None:
        unresolved = {
            parameter.name
            for parameter in child.parameters
            if parameter.kind in {"type", "value"}
            and parameter.name not in resolved
        }
        if not unresolved or declaration.array_length is not None:
            return
        scalar_inputs: list[tuple[str, ast.TypeSyntax]] = []
        for port in child.ports:
            if port.direction is not ast.Direction.INPUT:
                continue
            syntax = port.type_name
            if isinstance(syntax, ast.InterfaceTypeName):
                if syntax.kind is not ast.InterfaceKind.WIRE:
                    continue
                payload = syntax.payload_type
            else:
                payload = syntax
            scalar_inputs.extend((name, payload) for name in port.names or (port.name,))
        # Defaults used only in the implementation need no input inference.
        # In particular, do not evaluate forward sibling bindings merely to
        # infer an internal counter-width default. Resolve without defaults so
        # input-dependent parameters still infer from their actual port types.
        explicit_resolver = self._child_type_resolver(
            child, {name: value for name, value in resolved.items() if isinstance(value, int)}, types,
        )
        inference_inputs: list[tuple[str, ast.TypeSyntax]] = []
        for name, syntax in scalar_inputs:
            try:
                explicit_resolver.resolve(syntax)
            except type_resolution.UnresolvedTypeParameterError:
                inference_inputs.append((name, syntax))
        if not inference_inputs:
            return
        bindings: dict[str, ast.Expression] = {}
        candidates = tuple(
            (*declaration.bindings, *(
                ast.Assignment(
                    assignment.target.split(".", 1)[1], assignment.expression
                )
                for assignment in self.context.module.assignments
                if assignment.target.startswith(declaration.name + ".")
                and assignment.target.count(".") == 1
            ))
        )
        for binding in candidates:
            if binding.target in bindings:
                return
            bindings[binding.target] = binding.expression
        if not scalar_inputs or not all(name in bindings for name, _ in scalar_inputs):
            return
        parameter_map = {item.name: item for item in child.parameters}
        value_bindings = {
            name: value for name, value in resolved.items() if isinstance(value, int)
        }
        inference_resolver = self._child_type_resolver(
            child, {
                **{
                    item.name: item.default
                    for item in child.parameters
                    if item.default is not None
                },
                **value_bindings,
            },
            types,
        )
        remaining = inference_inputs
        while remaining:
            pending = []
            for port_name, formal_type in remaining:
                try:
                    actual_type = self._inference_expression_type(bindings[port_name])
                except _PendingInputType:
                    pending.append((port_name, formal_type))
                    continue
                self.context.expression_context.services.callable_specializer.bind_inferred_types(
                    parameter_map, types, value_bindings, inference_resolver,
                    ((formal_type, actual_type),), module_types=True,
                )
                resolved.update((name, str(type_)) for name, type_ in types.items())
                resolved.update(value_bindings)
            if len(pending) == len(remaining):
                # No default guesses or equation solving for an unanchored
                # inference cycle. Already inferred constraints are validated
                # again by the ordinary complete child-input binding owner.
                partial = self._child_type_resolver(child, value_bindings, types)
                for _, formal_type in pending:
                    try:
                        partial.resolve(formal_type)
                    except type_resolution.UnresolvedTypeParameterError:
                        if len(self._inference_arguments) > 1:
                            # Let the ancestor inspect its remaining independent
                            # inputs before diagnosing an unanchored type cycle.
                            raise _PendingInputType from None
                        raise SemanticError(
                            f"cyclic exact specialization inference for '{declaration.name}'; "
                            "supply an explicit type or width argument"
                        ) from None
                break
            remaining = pending

    def _apply_parameter_defaults(
        self,
        declaration: ast.InstanceDecl,
        child: ast.Module,
        resolved: dict[str, int | str],
        types: dict[str, ir_types.HardwareType],
    ) -> None:
        for parameter in child.parameters:
            if parameter.name in resolved or parameter.kind in {"constant", "callable"}:
                continue
            if parameter.kind == "type":
                raise SemanticError(
                    f"missing required type argument '{parameter.name}' for "
                    f"'{declaration.module}'; exact specialization inference "
                    "is ambiguous"
                )
            if parameter.default is None:
                raise SemanticError(
                    f"missing required value argument '{parameter.name}' for "
                    f"'{declaration.module}'"
                )
            default = parameter.default
            if isinstance(default, str):
                default = self.context.type_resolver._eval_constant_integer(
                    default,
                    description=f"value parameter '{parameter.name}'",
                    allow_zero=True,
                    allow_negative=True,
                    local_values={
                        name: value
                        for name, value in resolved.items()
                        if isinstance(value, int)
                    },
                    allow_resolver_parameters=False,
                )
            assert isinstance(default, int)
            resolved[parameter.name] = default
        for name in types:
            resolved[name] = str(types[name])

    def _bind_deferred_arguments(
        self,
        child: ast.Module,
        resolved: dict[str, int | str],
        types: dict[str, ir_types.HardwareType],
        deferred: list[ast.SpecializationArgument],
    ) -> InstanceSpecialization:
        for argument in deferred:
            assert argument.name is not None
            parameter = next(
                item for item in child.parameters if item.name == argument.name
            )
            if parameter.kind != "constant":
                continue
            name = (
                argument.value.text
                if isinstance(argument.value, ast.TypeName)
                else argument.value
            )
            if isinstance(name, str):
                self.resolve_parent_constant(name)
        deferred_names = {item.name for item in deferred}
        complete: list[ast.SpecializationArgument] = []
        for parameter in child.parameters:
            if parameter.name in deferred_names:
                complete.append(next(
                    item for item in deferred if item.name == parameter.name
                ))
            elif parameter.kind == "type":
                complete.append(ast.SpecializationArgument(
                    parameter.name, ast.TypeName(parameter.name)
                ))
            elif parameter.kind == "value":
                complete.append(ast.SpecializationArgument(
                    parameter.name, int(resolved[parameter.name])
                ))
        binding_declaration = ast.FunctionDecl(
            f"__module_specialization_{child.name}",
            (),
            ast.TypeName("bit"),
            ast.NumberExpr(0),
            child.parameters,
            source_identity=child.source_identity,
        )
        _, _, constants, callables = (
            self.context.expression_context.services.callable_specializer.bindings(
                binding_declaration,
                tuple(complete),
                (),
                self.context.expression_context,
                self.context.value_symbols,
                resolved_types=types,
            )
        )
        dependency = (
            self.context.expression_context.environment.generic_dependency_identity
        )
        for name, expression in constants.items():
            binding = self.context.expression_context.services.callable_specializer.specialization_binding(
                name, expression, dependency
            )
            resolved[name] = f"constant:{expression.type}:{binding.content_hash}"
        for name, binding in callables.items():
            metadata = self.context.expression_context.services.callable_specializer.specialization_binding(
                name, binding, dependency
            )
            resolved[name] = f"callable:{metadata.content_hash}"
        specialized_parameters = tuple(
            replace(
                parameter,
                default=(
                    resolved.get(parameter.name, parameter.default)
                    if parameter.kind == "value"
                    else parameter.default
                ),
            )
            for parameter in child.parameters
        )
        specializations = tuple(
            ir_module.Specialization(
                name=parameter.name,
                value=resolved[parameter.name],
            )
            for parameter in child.parameters
        )
        return (
            resolved,
            types,
            constants,
            callables,
            specialized_parameters,
            specializations,
        )


@dataclass(frozen=True)
class InstanceElaborationContext:
    """Recursive-analysis inputs used only while elaborating child modules."""

    specializer: InstanceSpecializer
    recursive_analyzer: RecursiveModuleAnalyzer
    analysis: semantic_context.AnalysisContext
    preparation: module_pipeline.DeclarationPreparationProduct
    active_instance_stack: tuple[str, ...]
    hierarchy_cache: object
    analysis_needs: object


@dataclass(frozen=True)
class InstanceElaborationProduct:
    """Typed child modules and physical instance identities."""

    instances: tuple[ir_module.Instance, ...]
    child_irs: tuple[tuple[str, ir_module.Module], ...]
    elaborated_instances: tuple[ir_module.ElaboratedInstance, ...]
    instance_names: frozenset[str]


class InstanceElaborator:
    """Own recursive child analysis and specialized output validation."""

    def __init__(self, context: InstanceElaborationContext) -> None:
        self.context = context
        self.base = context.specializer.context
        self.instances: list[ir_module.Instance] = []
        self.child_irs: dict[str, ir_module.Module] = {}
        self.elaborated: list[ir_module.ElaboratedInstance] = []
        self.names: set[str] = set()
        self._child_specializations: dict[
            tuple[object, ...], ir_module.Module
        ] = {}

    def analyze(self) -> InstanceElaborationProduct:
        for declaration in self.base.module.instances:
            self._elaborate(declaration)
        return InstanceElaborationProduct(
            tuple(self.instances),
            tuple(self.child_irs.items()),
            tuple(self.elaborated),
            frozenset(self.names),
        )

    def _elaborate(self, declaration: ast.InstanceDecl) -> None:
        with diagnostic_source(
            semantic_observations.declaration_origin(
                declaration.name_origin or declaration.origin,
                f"instance {declaration.name}",
                self.base.expression_context,
            )
        ):
            if declaration.name in self.names or declaration.name in self.base.symbols:
                raise SemanticError(f"duplicate instance '{declaration.name}'")
            if declaration.module not in self.context.specializer.known_modules:
                raise SemanticError(
                    f"unknown instantiated module '{declaration.module}'"
                )
            array_length = self._array_length(declaration)
            self.names.add(declaration.name)
            (
                resolved_arguments,
                resolved_types,
                constants,
                callables,
                specialized_parameters,
                specialization_tuple,
            ) = self.context.specializer.resolve(declaration)
            child_ast = self.context.specializer.specialized_child(
                declaration, specialized_parameters
            )
            semantic_observations.record_module_definition(
                self.base.expression_context, declaration, child_ast
            )
            child_ir = self._analyze_child(
                child_ast,
                resolved_arguments,
                resolved_types,
                constants,
                callables,
            )
            if array_length is not None:
                self._validate_array_child(declaration.name, child_ir)
            physical_names = (
                tuple(
                    f"{declaration.name}[{index}]" for index in range(array_length)
                )
                if array_length is not None
                else (declaration.name,)
            )
            self.child_irs[declaration.name] = child_ir
            for physical_name in physical_names:
                self.names.add(physical_name)
                instance = ir_module.Instance(
                    name=physical_name,
                    module=declaration.module,
                    specializations=specialization_tuple,
                    array_length=None,
                )
                self.instances.append(instance)
                self.child_irs[physical_name] = child_ir
            instance_clock, instance_reset = self._matched_domain(
                declaration.name, child_ir
            )
            if not isinstance(
                self.context.hierarchy_cache,
                ir_hierarchy.HierarchyTraversalCache,
            ):
                raise TypeError("instance elaboration requires a hierarchy traversal cache")
            specialization_identity = ir_hierarchy.module_specialization_identity(
                child_ir,
                typed_content_identity=self.context.hierarchy_cache.fingerprint(child_ir),
            )
            for physical_name in physical_names:
                instance = next(
                    item for item in self.instances if item.name == physical_name
                )
                self.elaborated.append(ir_module.ElaboratedInstance(
                    instance=instance,
                    child_module=child_ir.name,
                    clock=instance_clock,
                    reset=instance_reset,
                    instance_identity=hashlib.sha256(
                        f"{self.base.module.name}|{physical_name}|"
                        f"{declaration.module}|"
                        f"{tuple(sorted(resolved_arguments.items()))}".encode()
                    ).hexdigest()[:24],
                    semantic_path=(self.base.module.name, physical_name),
                    specialization_identity=specialization_identity,
                ))
                _validate_child_outputs(self.base, physical_name, child_ir)
                instance_outputs.publish_child_protocol_outputs(self.base, physical_name, child_ir)
                _project_child_csr_outputs(self.base, physical_name, child_ir)
            self._publish_child_value(declaration, child_ir, array_length)

    def _array_length(self, declaration: ast.InstanceDecl) -> int | None:
        length = (
            compile_time_evaluation.resolve_range_bound(
                declaration.array_length,
                self.base.expression_context,
                "instance array",
            )
            if declaration.array_length is not None
            else None
        )
        if length is not None and length < 1:
            raise SemanticError("instance array length must be positive")
        if length is not None and declaration.bindings:
            raise SemanticError(
                f"instance array '{declaration.name}' cannot use an inline binding "
                "block; bind each physical element with a compile-time indexed "
                "generate block"
            )
        if length is not None:
            self.base.expression_context.scope.instance_arrays[
                declaration.name
            ] = length
        return length

    def _analyze_child(
        self,
        child: ast.Module,
        resolved_arguments: dict[str, int | str],
        resolved_types: dict[str, ir_types.HardwareType],
        constants: dict[str, ir_expr.Expression],
        callables: dict[str, semantic_callables.StaticCallableBinding],
    ) -> ir_module.Module:
        context = self.context
        base = self.base
        analysis = context.analysis
        preparation = context.preparation
        inherited_domain = (
            base.clock_domains[0]
            if len(base.clock_domains) == 1 and _child_needs_domain(child)
            else None
        )
        dependency_closure = analysis.resolution.dependency_closure
        resolution_context = preparation.resolution_context
        cache_key = (
            child.source_identity,
            child.name,
            child.parameters,
            tuple(sorted(resolved_arguments.items())),
            tuple(sorted(resolved_types.items())),
            tuple(
                sorted(
                    (name, expression_semantic_identity(value))
                    for name, value in constants.items()
                )
            ),
            tuple(
                sorted(
                    (
                        name,
                        value.callee_identity,
                        value.parameter_types,
                        value.return_type,
                    )
                    for name, value in callables.items()
                )
            ),
            inherited_domain,
            base.source_unit,
            base.source_digest,
            base.enum_identity_namespace,
            analysis.resolution.root_module_identity,
            dependency_closure.identity if dependency_closure is not None else None,
            id(resolution_context),
            id(analysis.verification.formal_config),
            id(analysis.verification.formal_verifier),
            id(analysis.implementation.exploration_results),
            analysis.implementation.exploration_limits,
            id(preparation.compile_time_budget),
            id(preparation.real_quantize_cache),
            context.active_instance_stack,
            AnalysisNeeds(context.analysis_needs),
        )
        if context.analysis_needs == AnalysisNeeds.NONE:
            cached = self._child_specializations.get(cache_key)
            if cached is not None:
                return cached
        result = context.recursive_analyzer.analyze_module(
            child,
            exploration_results=analysis.implementation.exploration_results,
            intent_structural_cache=analysis.implementation.structural_cache,
            intent_exploration_limits=analysis.implementation.exploration_limits,
            formal_config=analysis.verification.formal_config,
            formal_verifier=analysis.verification.formal_verifier,
            specialization_type_bindings=resolved_types,
            specialization_constant_bindings=constants,
            specialization_callable_bindings=callables,
            compile_time_budget=preparation.compile_time_budget,
            _compile_time_real_quantize_cache=preparation.real_quantize_cache,
            source_unit=base.source_unit,
            source_digest=base.source_digest,
            allow_external_enum_inputs=True,
            enum_identity_namespace=base.enum_identity_namespace,
            resolution_context=preparation.resolution_context,
            root_module_identity=dependency_identity_for_source(
                child.source_identity,
                analysis.resolution.root_module_identity,
                analysis.resolution.dependency_closure,
            ),
            dependency_closure=analysis.resolution.dependency_closure,
            _imports_premerged=True,
            inherited_domain=inherited_domain,
            _instance_stack=context.active_instance_stack,
            _hierarchy_cache=context.hierarchy_cache,
            analysis_needs=context.analysis_needs,
            definition_resolutions=analysis.tooling.definition_resolutions,
            definition_declarations=analysis.tooling.definition_declarations,
            completion_scopes=analysis.tooling.completion_scopes,
            signature_help_calls=analysis.tooling.signature_help_calls,
        )
        if context.analysis_needs == AnalysisNeeds.NONE:
            self._child_specializations[cache_key] = result
        return result

    def _validate_array_child(
        self, name: str, child: ir_module.Module
    ) -> None:
        wire_only = all(
            port.protocol is ir_interfaces.InterfaceProtocol.WIRE
            for port in child.ports
        )
        ready_valid = any(
            port.protocol is ir_interfaces.InterfaceProtocol.READY_VALID
            for port in child.ports
        ) and all(
            port.protocol in {
                ir_interfaces.InterfaceProtocol.WIRE,
                ir_interfaces.InterfaceProtocol.READY_VALID,
            }
            for port in child.ports
        )
        if child.aggregate_protocol_endpoints and any(
            member.protocol is not ir_interfaces.InterfaceProtocol.READY_VALID
            for endpoint in child.aggregate_protocol_endpoints
            for member in endpoint.members
        ):
            raise SemanticError(
                f"instance array '{name}' supports only ready/valid aggregate protocol members"
            )
        _validate_request_response_array(name, child, wire_only)
        if not wire_only and not ready_valid:
            raise SemanticError(
                f"instance array '{name}' supports either wire-only children "
                "or mixed scalar/primitive ready-valid children; mixed or "
                "other protocol ports are not supported"
            )
        storage_count = len(child.fifos) + len(child.memories) + len(child.roms)
        scheduled = any(fifo.scheduled for fifo in child.fifos) or any(
            memory.scheduled for memory in child.memories
        )
        if storage_count and (
            child.registers or child.next_assignments or child.rules
        ) and not scheduled:
            raise SemanticError(
                f"instance array '{name}' does not support a legacy globally "
                "controlled storage-owning child combined with user registers, "
                "next-state assignments, or rules; use scheduled storage through "
                "ResolvedTransition"
            )
        if ready_valid and (child.memories or child.roms):
            raise SemanticError(
                f"ready/valid instance array '{name}' currently supports one "
                "FIFO but not synchronous memory or initialized ROM children"
            )
        if ready_valid and len(child.fifos) > 1:
            raise SemanticError(
                f"ready/valid instance array '{name}' currently supports at "
                "most one FIFO resource"
            )
        if wire_only and storage_count > 1:
            raise SemanticError(
                f"instance array '{name}' currently supports exactly one FIFO, "
                "synchronous memory, or initialized ROM resource"
            )
        if child.is_multi_clock:
            raise SemanticError(
                f"instance array '{name}' must share exactly one synchronous "
                "clock/reset domain; CDC children are not supported"
            )
        if ready_valid:
            if len(child.clock_domains) != 1:
                raise SemanticError(
                    f"ready/valid instance array '{name}' requires exactly one "
                    "synchronous clock/reset domain"
                )
            if any(
                connection.buffer_depth
                or connection.adapter is not None
                or connection.crossing is not None
                for connection in child.connections
            ):
                raise SemanticError(
                    f"ready/valid instance array '{name}' does not support child "
                    "buffering, adapters, or crossings"
                )
        if child.instances or child.elaborated_instances:
            _HIERARCHY_ANALYZER.validate_nested_instance_array_child(
                name,
                child,
                hierarchy_cache=self.context.hierarchy_cache,
            )

    def _matched_domain(
        self, name: str, child: ir_module.Module
    ) -> tuple[str | None, str | None]:
        if not child.is_sequential:
            return None, None
        matched: list[ir_cdc.ClockDomain] = []
        for child_domain in child.clock_domains:
            matches = tuple(
                domain for domain in self.base.clock_domains
                if domain == child_domain
            )
            if len(matches) != 1:
                available = ", ".join(
                    item.clock for item in self.base.clock_domains
                )
                raise SemanticError(
                    f"child '{name}' physical clock/reset contract "
                    f"({child_domain.clock}, {child_domain.reset}) does not match "
                    f"one exact parent domain; available domains: {available}"
                )
            matched.append(matches[0])
        return (
            (matched[0].clock, matched[0].reset)
            if len(matched) == 1
            else (None, None)
        )

    def _publish_child_value(
        self,
        declaration: ast.InstanceDecl,
        child: ir_module.Module,
        array_length: int | None,
    ) -> None:
        fields = tuple(
            ir_types.StructField(port.name, port.type) for port in child.outputs
        )
        if not fields or array_length is not None:
            return
        type_ = ir_types.StructType(f"__instance_{declaration.name}", fields)
        self.base.value_symbols[declaration.name] = ir_module.LocalValue(
            declaration.name,
            type_,
            ir_expr.InputRef(declaration.name, type_),
        )


def _child_needs_domain(child: ast.Module) -> bool:
    return bool(
        child.registers
        or child.next_assignments
        or child.rules
        or child.fifos
        or child.memories
        or child.roms
        or child.csr_blocks
        or any(
            isinstance(port.type_name, ast.InterfaceTypeName)
            for port in child.ports
        )
        or child.connections
        or child.connection_chains
    )


def _validate_request_response_array(
    name: str, child: ir_module.Module, wire_only: bool
) -> None:
    if not child.request_responses:
        return
    if len(child.request_responses) != 1:
        raise SemanticError(
            f"instance array '{name}' currently supports exactly one "
            "request/response interface per child"
        )
    if not wire_only:
        raise SemanticError(
            f"instance array '{name}' request/response children may expose "
            "only scalar wire ports beside the request/response interface"
        )
    interface = child.request_responses[0]
    if interface.max_outstanding <= 0 or (
        interface.ordering is not ir_interfaces.RequestResponseOrdering.IN_ORDER
    ):
        raise SemanticError(
            f"instance array '{name}' supports only positive max_outstanding "
            "with ordering in_order"
        )


def _validate_child_outputs(
    base: InstanceAnalysisContext,
    physical_name: str,
    child: ir_module.Module,
) -> None:
    context = base.expression_context
    for port in child.outputs:
        key = (physical_name, port.name)
        context.scope.instance_outputs[key] = port.type
        context.scope.instance_output_protocols[key] = port.protocol
        context.scope.instance_output_domains[key] = port.domain




def _project_child_csr_outputs(
    base: InstanceAnalysisContext,
    physical_name: str,
    child: ir_module.Module,
) -> None:
    projections = base.expression_context.scope.instance_csr_state_paths
    for block in child.csr_blocks:
        _project_csr_bindings(physical_name, block, projections)
        _project_csr_observations(physical_name, block, projections)
        for register in block.registers:
            for event in register.events:
                projections[
                    (
                        physical_name,
                        block.name,
                        "events",
                        register.name,
                        event.name,
                    )
                ] = (
                    ir_csr.csr_event_port_name(event),
                    event.canonical_type,
                    block.domain,
                )
        _project_split_views(physical_name, block, projections)


def _project_csr_bindings(
    physical_name: str, block: Any, projections: dict[tuple[str, ...], tuple]
) -> None:
    for binding in block.state_bindings:
        block_name, register_name, field_name = ir_csr.csr_named_state_path(
            block, binding
        )
        projection = (
            ir_csr.csr_state_port_name(binding),
            binding.canonical_type,
            block.domain,
        )
        key = (physical_name, block_name, register_name, field_name)
        projections[key] = projection
        projections[
            (physical_name, block_name, "state", register_name, field_name)
        ] = projection
        register = block.registers[
            binding.csr_field_id.register.declaration_ordinal
        ]
        if register.projection_path:
            projections[
                (physical_name, block_name, *register.projection_path, field_name)
            ] = projection
            projections[
                (
                    physical_name,
                    block_name,
                    "state",
                    *register.projection_path,
                    field_name,
                )
            ] = projection


def _project_csr_observations(
    physical_name: str, block: Any, projections: dict[tuple[str, ...], tuple]
) -> None:
    fields_by_identity = {
        field.identity: (register, field)
        for register in block.registers
        for field in register.fields
    }
    for observation in block.access_observations:
        register, field = fields_by_identity[observation.csr_field_id]
        entries = (
            ("read_hit", ir_csr.csr_read_hit_port_name(observation), ir_types.BitType()),
            (
                "write_hit",
                ir_csr.csr_observation_write_hit_port_name(observation),
                ir_types.BitType(),
            ),
            (
                "write_value",
                ir_csr.csr_observation_write_value_port_name(observation),
                observation.canonical_type,
            ),
            (
                "value",
                ir_csr.csr_observation_value_port_name(observation),
                observation.canonical_type,
            ),
        )
        for leaf, port_name, type_ in entries:
            projections[
                (
                    physical_name,
                    block.name,
                    "events",
                    register.name,
                    field.name,
                    leaf,
                )
            ] = (port_name, type_, block.domain)
        if field.access is ir_csr.CsrAccess.READ_ONLY:
            projections[
                (
                    physical_name,
                    block.name,
                    "status",
                    register.name,
                    field.name,
                )
            ] = (
                ir_csr.csr_observation_value_port_name(observation),
                observation.canonical_type,
                block.domain,
            )


def _project_split_views(
    physical_name: str, block: Any, projections: dict[tuple[str, ...], tuple]
) -> None:
    for view in block.split_views:
        projection = (
            ir_csr.csr_split_port_name(block, view),
            view.canonical_type,
            block.domain,
        )
        projections[
            (physical_name, block.name, view.name, view.field_name)
        ] = projection
        if view.projection_path:
            projections[
                (
                    physical_name,
                    block.name,
                    *view.projection_path,
                    view.field_name,
                )
            ] = projection
            projections[
                (
                    physical_name,
                    block.name,
                    "state",
                    *view.projection_path,
                    view.field_name,
                )
            ] = projection
        projections[
            (
                physical_name,
                block.name,
                "state",
                view.name,
                view.field_name,
            )
        ] = projection

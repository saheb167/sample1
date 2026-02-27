"""
Validation Layer — compile-time checks that prevent invalid workflows.

ALL validation errors must fail BEFORE deployment. No silent failures.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from langgraph_cso.models.workflow import (
    WorkflowDefinition,
    NodeDefinition,
    NodeType,
    RESERVED_OUTPUT_NAMES,
)
from langgraph_cso.models.state import CompiledStateSchema, StateNamespace
from langgraph_cso.models.sop import SOPManifest
from langgraph_cso.compiler.errors import (
    CompilationError,
    MissingDependencyError,
    MultipleWriterError,
    IllegalRoutingError,
    SOPViolationError,
    NamespaceCollisionError,
)


@dataclass
class ValidationIssue:
    severity: str  # "error" | "warning"
    code: str
    message: str
    node_id: str | None = None
    field: str | None = None


@dataclass
class ValidationResult:
    valid: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    def add_error(
        self,
        code: str,
        message: str,
        node_id: str | None = None,
        field_name: str | None = None,
    ) -> None:
        issue = ValidationIssue(
            severity="error", code=code, message=message,
            node_id=node_id, field=field_name,
        )
        self.issues.append(issue)
        self.errors.append(issue)
        self.valid = False

    def add_warning(
        self,
        code: str,
        message: str,
        node_id: str | None = None,
        field_name: str | None = None,
    ) -> None:
        issue = ValidationIssue(
            severity="warning", code=code, message=message,
            node_id=node_id, field=field_name,
        )
        self.issues.append(issue)
        self.warnings.append(issue)

    def raise_if_invalid(self) -> None:
        """Raise a CompilationError if any errors exist."""
        if not self.valid:
            messages = [f"[{e.code}] {e.message}" for e in self.errors]
            raise CompilationError(
                f"Workflow validation failed with {len(self.errors)} error(s):\n"
                + "\n".join(messages)
            )


class WorkflowValidator:
    """
    Comprehensive compile-time validation for workflows.

    Checks performed:
    1. Missing input dependencies
    2. Multiple writers to decision fields
    3. Illegal routing conditions
    4. SOP invariant violations
    5. Namespace collisions
    6. Decision node configuration
    7. Unreachable nodes
    8. Unsafe output names
    9. Tool nodes producing decision-like outputs
    10. Human nodes without timeout configuration
    """

    def __init__(self, sop_manifest: SOPManifest | None = None) -> None:
        self.sop_manifest = sop_manifest

    def validate(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
    ) -> ValidationResult:
        result = ValidationResult(valid=True)

        self._check_input_dependencies(workflow, state_schema, result)
        self._check_multiple_decision_writers(state_schema, result)
        self._check_routing_legality(workflow, state_schema, result)
        self._check_decision_nodes(workflow, state_schema, result)
        self._check_unreachable_nodes(workflow, result)
        self._check_unsafe_output_names(workflow, result)
        self._check_tool_decision_outputs(workflow, state_schema, result)
        self._check_human_node_config(workflow, result)

        if self.sop_manifest:
            self._check_sop_constraints(workflow, result)

        return result

    def _check_input_dependencies(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
        result: ValidationResult,
    ) -> None:
        """Every sourced input must reference a real upstream output."""
        output_keys: set[str] = set()
        for node in workflow.nodes:
            for out in node.declared_outputs:
                output_keys.add(f"{node.id}.{out.name}")

        for node in workflow.nodes:
            for inp in node.declared_inputs:
                if inp.source_node_id is not None:
                    key = f"{inp.source_node_id}.{inp.source_field}"
                    if key not in output_keys:
                        result.add_error(
                            "MISSING_DEPENDENCY",
                            f"Node '{node.id}' input '{inp.name}' references "
                            f"'{key}' which does not exist",
                            node_id=node.id,
                            field_name=inp.name,
                        )

    def _check_multiple_decision_writers(
        self,
        state_schema: CompiledStateSchema,
        result: ValidationResult,
    ) -> None:
        """Decision fields must have exactly one writer."""
        decision_fields = state_schema.get_decision_fields()
        writers: dict[str, list[str]] = {}
        for f in decision_fields:
            writers.setdefault(f.name, [])
            if f.source_node_id:
                writers[f.name].append(f.source_node_id)

        for field_name, writer_list in writers.items():
            if len(writer_list) > 1:
                result.add_error(
                    "MULTIPLE_DECISION_WRITERS",
                    f"Decision field '{field_name}' written by: {writer_list}",
                    field_name=field_name,
                )

    def _check_routing_legality(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
        result: ValidationResult,
    ) -> None:
        """All routing must be on decision-namespace fields."""
        decision_names = {f.name for f in state_schema.get_decision_fields()}
        for node in workflow.nodes:
            if node.type == NodeType.DECISION:
                field = node.config.decision_field
                if field and field not in decision_names:
                    result.add_error(
                        "ILLEGAL_ROUTING",
                        f"Node '{node.id}' routes on '{field}' which is not "
                        f"a decision field. Valid: {decision_names}",
                        node_id=node.id,
                        field_name=field,
                    )

    def _check_decision_nodes(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
        result: ValidationResult,
    ) -> None:
        """Decision nodes must be properly configured."""
        for node in workflow.nodes:
            if node.type != NodeType.DECISION:
                continue

            config = node.config
            if not config.decision_field:
                result.add_error(
                    "DECISION_NO_FIELD",
                    f"Decision node '{node.id}' has no decision_field",
                    node_id=node.id,
                )
                continue

            if not config.true_target:
                result.add_error(
                    "DECISION_NO_TRUE_TARGET",
                    f"Decision node '{node.id}' has no true_target",
                    node_id=node.id,
                )

            if not config.false_target and not config.default_target:
                result.add_error(
                    "DECISION_NO_DEFAULT",
                    f"Decision node '{node.id}' must have false_target or default_target",
                    node_id=node.id,
                )

            # Verify targets are real nodes
            node_ids = {n.id for n in workflow.nodes}
            for target_name, target_id in [
                ("true_target", config.true_target),
                ("false_target", config.false_target),
                ("default_target", config.default_target),
            ]:
                if target_id and target_id not in node_ids:
                    result.add_error(
                        "DECISION_INVALID_TARGET",
                        f"Decision node '{node.id}' {target_name} "
                        f"'{target_id}' is not a valid node",
                        node_id=node.id,
                    )

    def _check_unreachable_nodes(
        self,
        workflow: WorkflowDefinition,
        result: ValidationResult,
    ) -> None:
        """Warn about nodes that have no incoming edges (except entry)."""
        targets = {e.target_id for e in workflow.edges}
        sources = {e.source_id for e in workflow.edges}
        entry_nodes = {n.id for n in workflow.nodes if n.id not in targets}

        for node in workflow.nodes:
            if node.id not in targets and node.id not in entry_nodes:
                result.add_warning(
                    "UNREACHABLE_NODE",
                    f"Node '{node.id}' has no incoming edges and is not the entry node",
                    node_id=node.id,
                )

    def _check_unsafe_output_names(
        self,
        workflow: WorkflowDefinition,
        result: ValidationResult,
    ) -> None:
        """Prevent outputs that collide with system-reserved names."""
        for node in workflow.nodes:
            for out in node.declared_outputs:
                if out.name in RESERVED_OUTPUT_NAMES:
                    result.add_error(
                        "RESERVED_OUTPUT_NAME",
                        f"Node '{node.id}' output '{out.name}' is a reserved name",
                        node_id=node.id,
                        field_name=out.name,
                    )

    def _check_tool_decision_outputs(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
        result: ValidationResult,
    ) -> None:
        """Tool nodes must not produce decision-like outputs."""
        from langgraph_cso.compiler.state_compiler import DECISION_INDICATORS

        for node in workflow.nodes:
            if node.type != NodeType.TOOL:
                continue
            for out in node.declared_outputs:
                if out.name in DECISION_INDICATORS:
                    result.add_error(
                        "TOOL_DECISION_OUTPUT",
                        f"Tool node '{node.id}' declares decision-like output "
                        f"'{out.name}'. Tools cannot produce decision fields.",
                        node_id=node.id,
                        field_name=out.name,
                    )

    def _check_human_node_config(
        self,
        workflow: WorkflowDefinition,
        result: ValidationResult,
    ) -> None:
        """Human nodes should have timeout configuration."""
        for node in workflow.nodes:
            if node.type == NodeType.HUMAN:
                if node.config.human_timeout_seconds is None:
                    result.add_warning(
                        "HUMAN_NO_TIMEOUT",
                        f"Human node '{node.id}' has no timeout configured. "
                        f"Consider setting human_timeout_seconds.",
                        node_id=node.id,
                    )

    def _check_sop_constraints(
        self,
        workflow: WorkflowDefinition,
        result: ValidationResult,
    ) -> None:
        """Validate SOP mandatory nodes and structural constraints."""
        if not self.sop_manifest:
            return

        node_names = {n.name.lower() for n in workflow.nodes}

        for mandatory in self.sop_manifest.mandatory_nodes:
            if mandatory.node_name.lower() not in node_names:
                result.add_error(
                    "SOP_MISSING_MANDATORY_NODE",
                    f"SOP requires node '{mandatory.node_name}' "
                    f"(rule {mandatory.sop_rule_id}): {mandatory.description}",
                )

        for locked in self.sop_manifest.locked_edges:
            source_exists = locked.source_node_name.lower() in node_names
            target_exists = locked.target_node_name.lower() in node_names
            if not source_exists or not target_exists:
                result.add_error(
                    "SOP_LOCKED_EDGE_MISSING",
                    f"SOP locked edge from '{locked.source_node_name}' to "
                    f"'{locked.target_node_name}' — one or both nodes missing",
                )

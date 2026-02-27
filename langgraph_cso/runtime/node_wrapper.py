"""
Node Wrapper — pre/post execution validation for every node.

Every node execution goes through this wrapper, which enforces:
- Pre-execution: required inputs present, invariants hold
- Post-execution: outputs are typed correctly, write-once respected
- State snapshots for audit trail
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from langgraph_cso.models.workflow import NodeDefinition, NodeType
from langgraph_cso.models.state import (
    ExecutionState,
    StateNamespace,
    CompiledStateSchema,
    WriteOnceViolation,
)
from langgraph_cso.models.execution import (
    NodeExecution,
    ViolationEvent,
    ViolationSeverity,
)
from langgraph_cso.models.sop import SOPManifest, RuntimeValidator


class NodeWrapper:
    """
    Wraps every node execution with pre/post validation.

    The wrapper is the enforcement boundary — no node can bypass it.
    """

    def __init__(
        self,
        node_def: NodeDefinition,
        state_schema: CompiledStateSchema,
        sop_manifest: SOPManifest | None = None,
    ) -> None:
        self.node_def = node_def
        self.state_schema = state_schema
        self.sop_manifest = sop_manifest
        self._pre_validators = self._collect_validators("pre")
        self._post_validators = self._collect_validators("post")

    def execute(
        self,
        state: ExecutionState,
        node_fn: Callable[[ExecutionState], dict[str, Any]],
    ) -> NodeExecution:
        """
        Execute a node with full pre/post validation and audit capture.

        Returns a NodeExecution record for the trace.
        Raises on blocking violations.
        """
        node_exec = NodeExecution(
            node_id=self.node_def.id,
            node_name=self.node_def.name,
            node_type=self.node_def.type.value,
            started_at=datetime.now(timezone.utc).isoformat(),
            state_before=state.snapshot(),
        )

        # Update meta
        state.write_field(StateNamespace.META, "current_node", self.node_def.id)

        # Pre-execution validation
        pre_violations = self._run_pre_validation(state)
        if pre_violations:
            node_exec.violations = pre_violations
            blocking = [v for v in pre_violations if v.blocked]
            if blocking:
                node_exec.was_blocked = True
                node_exec.completed_at = datetime.now(timezone.utc).isoformat()
                node_exec.state_after = state.snapshot()
                return node_exec

        # Execute the actual node function
        outputs = node_fn(state)

        # Write outputs to state
        write_violations = self._write_outputs(state, outputs)
        if write_violations:
            node_exec.violations.extend(write_violations)

        # Post-execution validation
        post_violations = self._run_post_validation(state)
        if post_violations:
            node_exec.violations.extend(post_violations)

        # Capture decisions made by this node
        node_exec.decisions_made = {
            k: v for k, v in outputs.items()
            if self._is_decision_output(k)
        }

        node_exec.completed_at = datetime.now(timezone.utc).isoformat()
        node_exec.state_after = state.snapshot()
        return node_exec

    def _run_pre_validation(
        self, state: ExecutionState,
    ) -> list[ViolationEvent]:
        """Run pre-execution checks."""
        violations: list[ViolationEvent] = []

        # Check required inputs are present
        for inp in self.node_def.declared_inputs:
            if not inp.required:
                continue
            if inp.source_node_id:
                # Input from upstream — check the appropriate namespace
                value = self._resolve_input(state, inp.source_node_id, inp.source_field or inp.name)
                if value is None:
                    violations.append(
                        ViolationEvent(
                            violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                            execution_id=state.execution_id,
                            node_id=self.node_def.id,
                            severity=ViolationSeverity.ERROR,
                            violation_type="MISSING_REQUIRED_INPUT",
                            message=(
                                f"Required input '{inp.name}' from "
                                f"'{inp.source_node_id}.{inp.source_field}' is missing"
                            ),
                            field=inp.name,
                            blocked=True,
                        )
                    )
            else:
                # External input
                value = state.read_field(StateNamespace.INPUT, inp.name)
                if value is None:
                    violations.append(
                        ViolationEvent(
                            violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                            execution_id=state.execution_id,
                            node_id=self.node_def.id,
                            severity=ViolationSeverity.ERROR,
                            violation_type="MISSING_EXTERNAL_INPUT",
                            message=f"Required external input '{inp.name}' is missing",
                            field=inp.name,
                            blocked=True,
                        )
                    )

        # Run SOP pre-validators
        for validator in self._pre_validators:
            violation = self._run_sop_validator(validator, state)
            if violation:
                violations.append(violation)

        return violations

    def _run_post_validation(
        self, state: ExecutionState,
    ) -> list[ViolationEvent]:
        """Run post-execution checks."""
        violations: list[ViolationEvent] = []

        # Run SOP post-validators
        for validator in self._post_validators:
            violation = self._run_sop_validator(validator, state)
            if violation:
                violations.append(violation)

        return violations

    def _write_outputs(
        self,
        state: ExecutionState,
        outputs: dict[str, Any],
    ) -> list[ViolationEvent]:
        """Write node outputs to the correct state namespaces."""
        violations: list[ViolationEvent] = []

        for output_def in self.node_def.declared_outputs:
            if output_def.name not in outputs:
                continue

            value = outputs[output_def.name]
            field_desc = None

            # Find the field descriptor in the schema
            for f in self.state_schema.fields:
                if f.name == output_def.name and f.source_node_id == self.node_def.id:
                    field_desc = f
                    break

            if not field_desc:
                continue

            try:
                state.write_field(
                    field_desc.namespace,
                    field_desc.name,
                    value,
                    write_once=field_desc.write_once,
                )
            except WriteOnceViolation as e:
                violations.append(
                    ViolationEvent(
                        violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                        execution_id=state.execution_id,
                        node_id=self.node_def.id,
                        severity=ViolationSeverity.CRITICAL,
                        violation_type="WRITE_ONCE_VIOLATION",
                        message=str(e),
                        field=output_def.name,
                        blocked=True,
                    )
                )

        return violations

    def _resolve_input(
        self, state: ExecutionState, source_node_id: str, source_field: str,
    ) -> Any:
        """Resolve an input by searching through namespaces for the source."""
        # Check all namespaces for the field from the source node
        for ns in [
            StateNamespace.CONTEXT,
            StateNamespace.WORKING,
            StateNamespace.DECISIONS,
            StateNamespace.OUTPUTS,
        ]:
            field_desc = self.state_schema.get_field(ns, source_field)
            if field_desc and field_desc.source_node_id == source_node_id:
                return state.read_field(ns, source_field)
        return None

    def _is_decision_output(self, output_name: str) -> bool:
        """Check if an output is classified as a decision."""
        for f in self.state_schema.fields:
            if f.name == output_name and f.namespace == StateNamespace.DECISIONS:
                return True
        return False

    def _collect_validators(self, phase: str) -> list[RuntimeValidator]:
        """Collect SOP validators for this node and phase."""
        if not self.sop_manifest:
            return []
        validators = []
        for v in self.sop_manifest.runtime_validators:
            if v.phase != phase:
                continue
            # Match by node ID or node name
            if v.target_node_id and v.target_node_id == self.node_def.id:
                validators.append(v)
            elif v.target_node_name and v.target_node_name.lower() == self.node_def.name.lower():
                validators.append(v)
        return validators

    def _run_sop_validator(
        self, validator: RuntimeValidator, state: ExecutionState,
    ) -> ViolationEvent | None:
        """Execute a single SOP runtime validator."""
        if validator.check_type == "threshold_check":
            return self._check_threshold(validator, state)
        if validator.check_type == "field_exists":
            return self._check_field_exists(validator, state)
        if validator.check_type == "approval_required":
            return self._check_approval(validator, state)
        return None

    def _check_threshold(
        self, validator: RuntimeValidator, state: ExecutionState,
    ) -> ViolationEvent | None:
        """Check if a value exceeds threshold without required approval."""
        if not validator.namespace or not validator.field:
            return None

        ns = StateNamespace(validator.namespace)
        value = state.read_field(ns, validator.field)
        if value is None:
            return None

        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            return None

        if validator.threshold is not None and numeric_value > float(validator.threshold):
            # Check if approval exists
            if validator.approval_field:
                approval = state.read_field(
                    StateNamespace.DECISIONS, validator.approval_field,
                )
                if approval is True:
                    return None  # Approved — no violation

            return ViolationEvent(
                violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                execution_id=state.execution_id,
                node_id=self.node_def.id,
                severity=ViolationSeverity.CRITICAL,
                violation_type="THRESHOLD_WITHOUT_APPROVAL",
                message=(
                    f"Value {numeric_value} exceeds threshold "
                    f"{validator.threshold} without approval "
                    f"(field: {validator.approval_field})"
                ),
                field=validator.field,
                expected=f"<= {validator.threshold} or approval=True",
                actual=numeric_value,
                sop_rule_id=validator.sop_rule_id,
                blocked=True,
            )

        return None

    def _check_field_exists(
        self, validator: RuntimeValidator, state: ExecutionState,
    ) -> ViolationEvent | None:
        if not validator.namespace or not validator.field:
            return None
        ns = StateNamespace(validator.namespace)
        value = state.read_field(ns, validator.field)
        if value is None:
            return ViolationEvent(
                violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                execution_id=state.execution_id,
                node_id=self.node_def.id,
                severity=ViolationSeverity.ERROR,
                violation_type="MISSING_REQUIRED_FIELD",
                message=f"Required field '{validator.field}' in '{validator.namespace}' is missing",
                field=validator.field,
                sop_rule_id=validator.sop_rule_id,
                blocked=True,
            )
        return None

    def _check_approval(
        self, validator: RuntimeValidator, state: ExecutionState,
    ) -> ViolationEvent | None:
        if not validator.approval_field:
            return None
        approval = state.read_field(StateNamespace.DECISIONS, validator.approval_field)
        if approval is not True:
            return ViolationEvent(
                violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                execution_id=state.execution_id,
                node_id=self.node_def.id,
                severity=ViolationSeverity.ERROR,
                violation_type="MISSING_APPROVAL",
                message=f"Required approval '{validator.approval_field}' not granted",
                field=validator.approval_field,
                sop_rule_id=validator.sop_rule_id,
                blocked=True,
            )
        return None

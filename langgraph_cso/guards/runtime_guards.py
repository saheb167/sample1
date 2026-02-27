"""
Runtime Guard Layer — defense-in-depth enforcement.

Even if the graph compiles successfully, these guards enforce
constraints at runtime. They are the last line of defense.

Guards:
1. Threshold without approval → block
2. Missing required decisions → block
3. Write-once overwrite attempt → block
4. State invariant violations → block
5. Unauthorized namespace writes → block

All violations are logged as structured events.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from langgraph_cso.models.state import (
    ExecutionState,
    StateNamespace,
    CompiledStateSchema,
)
from langgraph_cso.models.sop import SOPManifest, StateInvariant
from langgraph_cso.models.execution import ViolationEvent, ViolationSeverity


@dataclass
class GuardResult:
    """Result of a guard check."""

    passed: bool
    violations: list[ViolationEvent] = field(default_factory=list)
    blocked: bool = False

    @property
    def blocking_violations(self) -> list[ViolationEvent]:
        return [v for v in self.violations if v.blocked]


class RuntimeGuardLayer:
    """
    Runtime guard layer — checks that run at every state transition.

    These are independent of the node wrapper pre/post validation.
    They operate at the state level and enforce global invariants.
    """

    def __init__(
        self,
        state_schema: CompiledStateSchema,
        sop_manifest: SOPManifest | None = None,
    ) -> None:
        self.state_schema = state_schema
        self.sop_manifest = sop_manifest

    def check_all(
        self,
        state: ExecutionState,
        node_id: str,
    ) -> GuardResult:
        """Run all guard checks and return aggregated result."""
        all_violations: list[ViolationEvent] = []

        checks = [
            self.check_write_once_integrity(state, node_id),
            self.check_namespace_isolation(state, node_id),
            self.check_decision_completeness(state, node_id),
        ]

        if self.sop_manifest:
            checks.append(
                self.check_sop_invariants(state, node_id)
            )
            checks.append(
                self.check_threshold_guards(state, node_id)
            )

        for result in checks:
            all_violations.extend(result.violations)

        blocked = any(v.blocked for v in all_violations)
        return GuardResult(
            passed=not blocked,
            violations=all_violations,
            blocked=blocked,
        )

    def check_write_once_integrity(
        self,
        state: ExecutionState,
        node_id: str,
    ) -> GuardResult:
        """
        Verify that write-once fields have not been corrupted.
        This is a defense-in-depth check — the state model already
        enforces write-once, but this catches any bypasses.
        """
        violations: list[ViolationEvent] = []
        write_once_keys = self.state_schema.get_write_once_fields()

        # All write-once fields should be in the _written_fields tracker
        # if they have values. If a field has a value but wasn't tracked,
        # something is wrong.
        for key in write_once_keys:
            parts = key.split(".", 1)
            if len(parts) != 2:
                continue
            ns_str, name = parts
            ns = StateNamespace(ns_str)
            value = state.read_field(ns, name)
            if value is not None and key not in state._written_fields:
                violations.append(
                    ViolationEvent(
                        violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                        execution_id=state.execution_id,
                        node_id=node_id,
                        severity=ViolationSeverity.CRITICAL,
                        violation_type="WRITE_ONCE_INTEGRITY_FAILURE",
                        message=(
                            f"Write-once field '{key}' has a value but was "
                            f"not tracked through the write path. Possible bypass."
                        ),
                        field=name,
                        blocked=True,
                    )
                )

        return GuardResult(
            passed=len(violations) == 0,
            violations=violations,
            blocked=any(v.blocked for v in violations),
        )

    def check_namespace_isolation(
        self,
        state: ExecutionState,
        node_id: str,
    ) -> GuardResult:
        """
        Verify namespace isolation — fields should only exist in
        their designated namespace.
        """
        violations: list[ViolationEvent] = []
        field_namespaces: dict[str, StateNamespace] = {}

        for f in self.state_schema.fields:
            field_namespaces[f.name] = f.namespace

        # Check each namespace for fields that don't belong
        for ns in StateNamespace:
            ns_dict = state.get_namespace_dict(ns)
            for field_name in ns_dict:
                expected_ns = field_namespaces.get(field_name)
                if expected_ns is not None and expected_ns != ns:
                    violations.append(
                        ViolationEvent(
                            violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                            execution_id=state.execution_id,
                            node_id=node_id,
                            severity=ViolationSeverity.CRITICAL,
                            violation_type="NAMESPACE_ISOLATION_VIOLATION",
                            message=(
                                f"Field '{field_name}' found in namespace "
                                f"'{ns.value}' but should be in '{expected_ns.value}'"
                            ),
                            field=field_name,
                            expected=expected_ns.value,
                            actual=ns.value,
                            blocked=True,
                        )
                    )

        return GuardResult(
            passed=len(violations) == 0,
            violations=violations,
            blocked=any(v.blocked for v in violations),
        )

    def check_decision_completeness(
        self,
        state: ExecutionState,
        node_id: str,
    ) -> GuardResult:
        """
        Check if required decisions have been made.
        This is a soft check — it warns but doesn't block
        (blocking happens at the node level).
        """
        violations: list[ViolationEvent] = []
        decision_fields = self.state_schema.get_decision_fields()

        for f in decision_fields:
            value = state.read_field(StateNamespace.DECISIONS, f.name)
            if value is None:
                violations.append(
                    ViolationEvent(
                        violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                        execution_id=state.execution_id,
                        node_id=node_id,
                        severity=ViolationSeverity.WARNING,
                        violation_type="MISSING_DECISION",
                        message=f"Decision field '{f.name}' has not been set yet",
                        field=f.name,
                        blocked=False,
                    )
                )

        return GuardResult(
            passed=True,  # Warnings don't fail
            violations=violations,
            blocked=False,
        )

    def check_sop_invariants(
        self,
        state: ExecutionState,
        node_id: str,
    ) -> GuardResult:
        """Check all SOP state invariants."""
        if not self.sop_manifest:
            return GuardResult(passed=True)

        violations: list[ViolationEvent] = []

        for invariant in self.sop_manifest.state_invariants:
            violation = self._check_invariant(invariant, state, node_id)
            if violation:
                violations.append(violation)

        return GuardResult(
            passed=not any(v.blocked for v in violations),
            violations=violations,
            blocked=any(v.blocked for v in violations),
        )

    def check_threshold_guards(
        self,
        state: ExecutionState,
        node_id: str,
    ) -> GuardResult:
        """
        Specific guard: refund > threshold without approval → block.
        """
        if not self.sop_manifest:
            return GuardResult(passed=True)

        violations: list[ViolationEvent] = []

        for invariant in self.sop_manifest.state_invariants:
            if invariant.invariant_type != "threshold_requires":
                continue

            ns = StateNamespace(invariant.namespace)
            value = state.read_field(ns, invariant.field)
            if value is None:
                continue

            try:
                numeric_value = float(value)
            except (TypeError, ValueError):
                continue

            if invariant.threshold is not None and numeric_value > float(invariant.threshold):
                # Check if the required condition is met
                if invariant.condition_field and invariant.condition_namespace:
                    cond_ns = StateNamespace(invariant.condition_namespace)
                    approval = state.read_field(cond_ns, invariant.condition_field)
                    if approval is True:
                        continue  # Condition met, no violation

                violations.append(
                    ViolationEvent(
                        violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                        execution_id=state.execution_id,
                        node_id=node_id,
                        severity=ViolationSeverity.CRITICAL,
                        violation_type="THRESHOLD_GUARD_VIOLATION",
                        message=(
                            f"Value {numeric_value} in '{invariant.namespace}.{invariant.field}' "
                            f"exceeds threshold {invariant.threshold} without "
                            f"'{invariant.condition_field}' approval"
                        ),
                        field=invariant.field,
                        expected=f"<= {invariant.threshold} or {invariant.condition_field}=True",
                        actual=numeric_value,
                        sop_rule_id=invariant.sop_rule_id,
                        blocked=True,
                    )
                )

        return GuardResult(
            passed=not any(v.blocked for v in violations),
            violations=violations,
            blocked=any(v.blocked for v in violations),
        )

    def _check_invariant(
        self,
        invariant: StateInvariant,
        state: ExecutionState,
        node_id: str,
    ) -> ViolationEvent | None:
        """Check a single SOP invariant."""
        if invariant.invariant_type == "must_be_set":
            ns = StateNamespace(invariant.namespace)
            value = state.read_field(ns, invariant.field)
            if invariant.required_value is not None:
                if value != invariant.required_value:
                    return ViolationEvent(
                        violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                        execution_id=state.execution_id,
                        node_id=node_id,
                        severity=ViolationSeverity.ERROR,
                        violation_type="SOP_INVARIANT_VIOLATION",
                        message=(
                            f"Invariant '{invariant.description}' violated: "
                            f"'{invariant.field}' is {value}, "
                            f"expected {invariant.required_value}"
                        ),
                        field=invariant.field,
                        expected=invariant.required_value,
                        actual=value,
                        sop_rule_id=invariant.sop_rule_id,
                        blocked=True,
                    )

        # threshold_requires is handled by check_threshold_guards
        return None

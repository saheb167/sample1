"""Tests for the Runtime Guard Layer."""

import pytest

from langgraph_cso.models.state import (
    ExecutionState,
    StateNamespace,
    CompiledStateSchema,
    StateFieldDescriptor,
)
from langgraph_cso.models.sop import (
    SOPManifest,
    StateInvariant,
)
from langgraph_cso.guards.runtime_guards import RuntimeGuardLayer


def _make_state(**kwargs) -> ExecutionState:
    defaults = {
        "execution_id": "e1",
        "workflow_id": "w1",
        "tenant_id": "t1",
        "graph_version": "v1",
    }
    defaults.update(kwargs)
    return ExecutionState(**defaults)


def _make_schema(fields: list[StateFieldDescriptor]) -> CompiledStateSchema:
    return CompiledStateSchema(
        workflow_id="w1",
        workflow_version="1.0.0",
        fields=fields,
    )


class TestRuntimeGuardLayer:
    def test_write_once_integrity_passes_clean_state(self):
        state = _make_state()
        state.write_field(
            StateNamespace.DECISIONS, "approved", True, write_once=True,
        )
        schema = _make_schema([
            StateFieldDescriptor(
                name="approved",
                namespace=StateNamespace.DECISIONS,
                field_type="bool",
                write_once=True,
                source_node_id="human1",
            ),
        ])
        guard = RuntimeGuardLayer(schema)
        result = guard.check_write_once_integrity(state, "node1")
        assert result.passed

    def test_threshold_guard_blocks_unapproved(self):
        state = _make_state()
        state.write_field(StateNamespace.CONTEXT, "refund_amount", 15000.0)
        # No approval set

        schema = _make_schema([])
        manifest = SOPManifest(
            sop_id="sop1",
            sop_version="1.0.0",
            sop_name="Test SOP",
            state_invariants=[
                StateInvariant(
                    invariant_id="inv1",
                    description="Threshold check",
                    sop_rule_id="r1",
                    namespace="context",
                    field="refund_amount",
                    invariant_type="threshold_requires",
                    condition_field="approved",
                    condition_namespace="decisions",
                    threshold=10000.0,
                ),
            ],
        )
        guard = RuntimeGuardLayer(schema, sop_manifest=manifest)
        result = guard.check_threshold_guards(state, "process-refund")
        assert not result.passed
        assert result.blocked
        assert len(result.violations) == 1
        assert result.violations[0].violation_type == "THRESHOLD_GUARD_VIOLATION"

    def test_threshold_guard_passes_with_approval(self):
        state = _make_state()
        state.write_field(StateNamespace.CONTEXT, "refund_amount", 15000.0)
        state.write_field(
            StateNamespace.DECISIONS, "approved", True, write_once=True,
        )

        schema = _make_schema([])
        manifest = SOPManifest(
            sop_id="sop1",
            sop_version="1.0.0",
            sop_name="Test SOP",
            state_invariants=[
                StateInvariant(
                    invariant_id="inv1",
                    description="Threshold check",
                    sop_rule_id="r1",
                    namespace="context",
                    field="refund_amount",
                    invariant_type="threshold_requires",
                    condition_field="approved",
                    condition_namespace="decisions",
                    threshold=10000.0,
                ),
            ],
        )
        guard = RuntimeGuardLayer(schema, sop_manifest=manifest)
        result = guard.check_threshold_guards(state, "process-refund")
        assert result.passed

    def test_threshold_guard_passes_under_threshold(self):
        state = _make_state()
        state.write_field(StateNamespace.CONTEXT, "refund_amount", 5000.0)

        schema = _make_schema([])
        manifest = SOPManifest(
            sop_id="sop1",
            sop_version="1.0.0",
            sop_name="Test SOP",
            state_invariants=[
                StateInvariant(
                    invariant_id="inv1",
                    description="Threshold check",
                    sop_rule_id="r1",
                    namespace="context",
                    field="refund_amount",
                    invariant_type="threshold_requires",
                    condition_field="approved",
                    condition_namespace="decisions",
                    threshold=10000.0,
                ),
            ],
        )
        guard = RuntimeGuardLayer(schema, sop_manifest=manifest)
        result = guard.check_threshold_guards(state, "process-refund")
        assert result.passed

    def test_decision_completeness_warns_on_missing(self):
        state = _make_state()
        schema = _make_schema([
            StateFieldDescriptor(
                name="approved",
                namespace=StateNamespace.DECISIONS,
                field_type="bool",
                write_once=True,
                source_node_id="human1",
            ),
        ])
        guard = RuntimeGuardLayer(schema)
        result = guard.check_decision_completeness(state, "node1")
        assert result.passed  # Warnings don't fail
        assert len(result.violations) == 1
        assert result.violations[0].violation_type == "MISSING_DECISION"

    def test_sop_invariant_must_be_set_blocks(self):
        state = _make_state()
        state.write_field(StateNamespace.CONTEXT, "is_delivered", False)

        schema = _make_schema([])
        manifest = SOPManifest(
            sop_id="sop1",
            sop_version="1.0.0",
            sop_name="Test SOP",
            state_invariants=[
                StateInvariant(
                    invariant_id="inv_delivery",
                    description="Must be delivered",
                    sop_rule_id="r1",
                    namespace="context",
                    field="is_delivered",
                    invariant_type="must_be_set",
                    required_value=True,
                ),
            ],
        )
        guard = RuntimeGuardLayer(schema, sop_manifest=manifest)
        result = guard.check_sop_invariants(state, "refund-node")
        assert not result.passed
        assert result.blocked

    def test_check_all_aggregates_results(self):
        state = _make_state()
        state.write_field(StateNamespace.CONTEXT, "refund_amount", 20000.0)

        schema = _make_schema([
            StateFieldDescriptor(
                name="approved",
                namespace=StateNamespace.DECISIONS,
                field_type="bool",
                write_once=True,
                source_node_id="human1",
            ),
        ])
        manifest = SOPManifest(
            sop_id="sop1",
            sop_version="1.0.0",
            sop_name="Test SOP",
            state_invariants=[
                StateInvariant(
                    invariant_id="inv1",
                    description="Threshold check",
                    sop_rule_id="r1",
                    namespace="context",
                    field="refund_amount",
                    invariant_type="threshold_requires",
                    condition_field="approved",
                    condition_namespace="decisions",
                    threshold=10000.0,
                ),
            ],
        )
        guard = RuntimeGuardLayer(schema, sop_manifest=manifest)
        result = guard.check_all(state, "process-refund")
        assert not result.passed
        # Should have both threshold guard violation and missing decision warning
        assert len(result.violations) >= 1

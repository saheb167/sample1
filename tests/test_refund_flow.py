"""
Integration tests for the complete refund flow example.

These tests exercise the full pipeline:
Workflow JSON → SOP → Compile → Validate → Execute → Audit
"""

import pytest

from langgraph_cso.models.execution import ExecutionStatus
from langgraph_cso.examples.refund_flow import (
    REFUND_SOP_TEXT,
    REFUND_WORKFLOW_JSON,
    build_refund_orchestrator,
    check_delivery_fn,
    assess_refund_fn,
    process_refund_fn,
    notify_customer_fn,
    reject_not_delivered_fn,
    reject_not_approved_fn,
)
from langgraph_cso.runtime.human_loop import HumanDecision


class TestRefundFlowCompilation:
    def test_sop_loads_successfully(self):
        orchestrator = build_refund_orchestrator()
        assert orchestrator.sop_manifest is not None
        assert orchestrator.sop_manifest.sop_version == "1.0.0"

    def test_workflow_compiles_successfully(self):
        orchestrator = build_refund_orchestrator()
        assert orchestrator.compiled_graph is not None
        assert orchestrator.state_schema is not None

    def test_compiled_graph_has_correct_entry(self):
        orchestrator = build_refund_orchestrator()
        assert orchestrator.compiled_graph.entry_node == "check-delivery"

    def test_state_schema_has_decision_fields(self):
        orchestrator = build_refund_orchestrator()
        decision_fields = orchestrator.state_schema.get_decision_fields()
        decision_names = {f.name for f in decision_fields}
        assert "is_delivered" in decision_names
        assert "needs_escalation" in decision_names
        assert "approved" in decision_names

    def test_state_schema_has_context_fields(self):
        orchestrator = build_refund_orchestrator()
        from langgraph_cso.models.state import StateNamespace
        context_fields = orchestrator.state_schema.get_namespace_fields(
            StateNamespace.CONTEXT,
        )
        context_names = {f.name for f in context_fields}
        assert "refund_transaction_id" in context_names

    def test_sop_explanation_available(self):
        orchestrator = build_refund_orchestrator()
        explanation = orchestrator.get_sop_explanation()
        assert explanation is not None
        assert explanation["sop_name"] == "Refund SOP"
        assert len(explanation["rules"]) > 0
        assert len(explanation["mandatory_nodes"]) > 0


class TestRefundFlowExecution:
    def test_small_refund_straight_through(self):
        """ORD-001: delivered, ₹5,000 — no escalation needed."""
        orchestrator = build_refund_orchestrator()
        trace = orchestrator.execute(
            inputs={"order_id": "ORD-001"},
            execution_id="test-small-001",
        )
        assert trace.status == ExecutionStatus.COMPLETED
        # Should have executed: check-delivery, delivery-gate, assess-refund,
        # escalation-gate, process-refund, notify-customer
        node_ids = [ne.node_id for ne in trace.node_executions]
        assert "check-delivery" in node_ids
        assert "process-refund" in node_ids
        assert "notify-customer" in node_ids
        # Should NOT have gone through l2-approval
        assert "l2-approval" not in node_ids

    def test_not_delivered_rejected(self):
        """ORD-003: not delivered — should be rejected."""
        orchestrator = build_refund_orchestrator()
        trace = orchestrator.execute(
            inputs={"order_id": "ORD-003"},
            execution_id="test-not-delivered-001",
        )
        assert trace.status == ExecutionStatus.COMPLETED
        node_ids = [ne.node_id for ne in trace.node_executions]
        assert "check-delivery" in node_ids
        assert "reject-not-delivered" in node_ids
        # Should NOT reach process-refund
        assert "process-refund" not in node_ids

    def test_large_refund_pauses_at_human(self):
        """ORD-002: delivered, ₹15,000 — should pause at L2 approval."""
        orchestrator = build_refund_orchestrator()
        trace = orchestrator.execute(
            inputs={"order_id": "ORD-002"},
            execution_id="test-large-001",
        )
        assert trace.status == ExecutionStatus.PAUSED
        assert trace.paused_at_node == "l2-approval"

    def test_large_refund_approved_completes(self):
        """ORD-002: delivered, ₹15,000 — L2 approves → completes."""
        orchestrator = build_refund_orchestrator()
        trace = orchestrator.execute(
            inputs={"order_id": "ORD-002"},
            execution_id="test-large-approved-001",
        )
        assert trace.status == ExecutionStatus.PAUSED

        # L2 approves
        decision = HumanDecision(
            execution_id="test-large-approved-001",
            node_id="l2-approval",
            reviewer_id="reviewer-1",
            decisions={"approved": True},
        )
        resume_trace = orchestrator.resume_execution(
            "test-large-approved-001", decision,
        )
        assert resume_trace.status == ExecutionStatus.COMPLETED
        node_ids = [ne.node_id for ne in resume_trace.node_executions]
        assert "process-refund" in node_ids
        assert "notify-customer" in node_ids

    def test_large_refund_rejected_by_l2(self):
        """ORD-002: delivered, ₹15,000 — L2 rejects."""
        orchestrator = build_refund_orchestrator()
        trace = orchestrator.execute(
            inputs={"order_id": "ORD-002"},
            execution_id="test-large-rejected-001",
        )
        assert trace.status == ExecutionStatus.PAUSED

        # L2 rejects
        decision = HumanDecision(
            execution_id="test-large-rejected-001",
            node_id="l2-approval",
            reviewer_id="reviewer-1",
            decisions={"approved": False},
        )
        resume_trace = orchestrator.resume_execution(
            "test-large-rejected-001", decision,
        )
        assert resume_trace.status == ExecutionStatus.COMPLETED
        node_ids = [ne.node_id for ne in resume_trace.node_executions]
        assert "reject-not-approved" in node_ids
        assert "process-refund" not in node_ids


class TestRefundFlowAudit:
    def test_replay_contains_all_steps(self):
        orchestrator = build_refund_orchestrator()
        orchestrator.execute(
            inputs={"order_id": "ORD-001"},
            execution_id="test-audit-001",
        )
        replay = orchestrator.replay("test-audit-001")
        assert replay is not None
        assert replay["execution_id"] == "test-audit-001"
        assert replay["status"] == "completed"
        assert len(replay["steps"]) > 0

    def test_replay_shows_decisions(self):
        orchestrator = build_refund_orchestrator()
        orchestrator.execute(
            inputs={"order_id": "ORD-001"},
            execution_id="test-audit-decisions-001",
        )
        replay = orchestrator.replay("test-audit-decisions-001")
        assert replay is not None
        assert len(replay["decision_audit"]) > 0

    def test_replay_nonexistent_returns_none(self):
        orchestrator = build_refund_orchestrator()
        result = orchestrator.replay("nonexistent-id")
        assert result is None

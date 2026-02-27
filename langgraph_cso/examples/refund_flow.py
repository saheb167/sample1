"""
Refund Flow Example — complete implementation of the required scenario.

SOP Rules:
1. Refund only if delivered
2. Refund > ₹10,000 requires L2 approval
3. Customer must be notified

This example demonstrates:
- Full graph JSON definition
- SOP ingestion and enforcement
- Compiled state schema
- LangGraph wiring
- Runtime validation
- Example execution with and without approval
- Human-in-the-loop flow
"""

from __future__ import annotations

from typing import Any

from langgraph_cso.models.workflow import (
    WorkflowDefinition,
    NodeDefinition,
    NodeType,
    EdgeDefinition,
    DeclaredField,
    FieldType,
    NodeConfig,
    NodeConstraint,
)
from langgraph_cso.models.state import ExecutionState, StateNamespace
from langgraph_cso.orchestrator import Orchestrator
from langgraph_cso.runtime.human_loop import HumanDecision


# ── SOP Text ──────────────────────────────────────────────────────────

REFUND_SOP_TEXT = """
Refund Standard Operating Procedure v1.0

1. Refund only if order has been delivered.
2. Refund amount greater than 10000 requires L2 approval.
3. Customer must be notified of the refund decision.
4. All refund decisions must be logged for audit.
"""


# ── Workflow JSON Definition ──────────────────────────────────────────

REFUND_WORKFLOW_JSON: dict[str, Any] = {
    "workflow_id": "refund-flow-v1",
    "workflow_name": "Customer Refund Processing",
    "version": "1.0.0",
    "tenant_id": "tenant-acme-corp",
    "nodes": [
        {
            "id": "check-delivery",
            "name": "Check Delivery Status",
            "type": "agent",
            "declared_inputs": [
                {
                    "name": "order_id",
                    "field_type": "string",
                    "description": "The order to check",
                    "required": True,
                },
            ],
            "declared_outputs": [
                {
                    "name": "is_delivered",
                    "field_type": "boolean",
                    "description": "Whether the order has been delivered",
                },
                {
                    "name": "delivery_details",
                    "field_type": "object",
                    "description": "Delivery metadata",
                },
            ],
        },
        {
            "id": "delivery-gate",
            "name": "Delivery Gate",
            "type": "decision",
            "declared_inputs": [
                {
                    "name": "is_delivered",
                    "field_type": "boolean",
                    "source_node_id": "check-delivery",
                    "source_field": "is_delivered",
                },
            ],
            "declared_outputs": [],
            "config": {
                "decision_field": "is_delivered",
                "true_target": "assess-refund",
                "false_target": "reject-not-delivered",
            },
        },
        {
            "id": "reject-not-delivered",
            "name": "Reject - Not Delivered",
            "type": "tool",
            "declared_inputs": [
                {
                    "name": "order_id",
                    "field_type": "string",
                },
            ],
            "declared_outputs": [
                {
                    "name": "rejection_reason",
                    "field_type": "string",
                    "description": "Reason for rejection",
                },
            ],
        },
        {
            "id": "assess-refund",
            "name": "Assess Refund",
            "type": "agent",
            "declared_inputs": [
                {
                    "name": "order_id",
                    "field_type": "string",
                },
                {
                    "name": "delivery_details",
                    "field_type": "object",
                    "source_node_id": "check-delivery",
                    "source_field": "delivery_details",
                },
            ],
            "declared_outputs": [
                {
                    "name": "refund_amount",
                    "field_type": "float",
                    "description": "Calculated refund amount",
                },
                {
                    "name": "needs_escalation",
                    "field_type": "boolean",
                    "description": "Whether L2 approval is needed",
                },
            ],
        },
        {
            "id": "escalation-gate",
            "name": "Escalation Gate",
            "type": "decision",
            "declared_inputs": [
                {
                    "name": "needs_escalation",
                    "field_type": "boolean",
                    "source_node_id": "assess-refund",
                    "source_field": "needs_escalation",
                },
            ],
            "declared_outputs": [],
            "config": {
                "decision_field": "needs_escalation",
                "true_target": "l2-approval",
                "false_target": "process-refund",
            },
        },
        {
            "id": "l2-approval",
            "name": "L2 Approval",
            "type": "human",
            "declared_inputs": [
                {
                    "name": "refund_amount",
                    "field_type": "float",
                    "source_node_id": "assess-refund",
                    "source_field": "refund_amount",
                },
            ],
            "declared_outputs": [
                {
                    "name": "approved",
                    "field_type": "boolean",
                    "description": "L2 approval decision",
                },
            ],
            "config": {
                "human_prompt_template": (
                    "Refund of ₹{refund_amount} requires L2 approval. "
                    "Please review and approve or reject."
                ),
                "human_timeout_seconds": 86400,
            },
        },
        {
            "id": "approval-gate",
            "name": "Approval Gate",
            "type": "decision",
            "declared_inputs": [
                {
                    "name": "approved",
                    "field_type": "boolean",
                    "source_node_id": "l2-approval",
                    "source_field": "approved",
                },
            ],
            "declared_outputs": [],
            "config": {
                "decision_field": "approved",
                "true_target": "process-refund",
                "false_target": "reject-not-approved",
            },
        },
        {
            "id": "reject-not-approved",
            "name": "Reject - Not Approved",
            "type": "tool",
            "declared_inputs": [
                {
                    "name": "order_id",
                    "field_type": "string",
                },
            ],
            "declared_outputs": [
                {
                    "name": "approval_rejection_reason",
                    "field_type": "string",
                    "description": "L2 rejection reason",
                },
            ],
        },
        {
            "id": "process-refund",
            "name": "Process Refund",
            "type": "tool",
            "declared_inputs": [
                {
                    "name": "order_id",
                    "field_type": "string",
                },
                {
                    "name": "refund_amount",
                    "field_type": "float",
                    "source_node_id": "assess-refund",
                    "source_field": "refund_amount",
                },
            ],
            "declared_outputs": [
                {
                    "name": "refund_transaction_id",
                    "field_type": "string",
                    "description": "Transaction ID of processed refund",
                },
            ],
            "config": {
                "tool_name": "payment_gateway.process_refund",
                "tool_version": "2.1.0",
            },
        },
        {
            "id": "notify-customer",
            "name": "Notify Customer",
            "type": "tool",
            "declared_inputs": [
                {
                    "name": "order_id",
                    "field_type": "string",
                },
                {
                    "name": "refund_transaction_id",
                    "field_type": "string",
                    "source_node_id": "process-refund",
                    "source_field": "refund_transaction_id",
                },
            ],
            "declared_outputs": [
                {
                    "name": "notification_sent",
                    "field_type": "boolean",
                    "description": "Whether notification was sent",
                },
            ],
            "config": {
                "tool_name": "notification.send_email",
                "tool_version": "1.0.0",
            },
        },
    ],
    "edges": [
        {"source_id": "check-delivery", "target_id": "delivery-gate"},
        {"source_id": "delivery-gate", "target_id": "assess-refund", "condition": "true"},
        {"source_id": "delivery-gate", "target_id": "reject-not-delivered", "condition": "false"},
        {"source_id": "assess-refund", "target_id": "escalation-gate"},
        {"source_id": "escalation-gate", "target_id": "l2-approval", "condition": "true"},
        {"source_id": "escalation-gate", "target_id": "process-refund", "condition": "false"},
        {"source_id": "l2-approval", "target_id": "approval-gate"},
        {"source_id": "approval-gate", "target_id": "process-refund", "condition": "true"},
        {"source_id": "approval-gate", "target_id": "reject-not-approved", "condition": "false"},
        {"source_id": "process-refund", "target_id": "notify-customer"},
    ],
}


# ── Node Implementation Functions ─────────────────────────────────────

def check_delivery_fn(state: ExecutionState) -> dict[str, Any]:
    """Simulate checking delivery status from order system."""
    order_id = state.read_field(StateNamespace.INPUT, "order_id")
    # Simulated lookup — in production this calls the order service
    delivered_orders = {"ORD-001", "ORD-002", "ORD-004"}
    is_delivered = order_id in delivered_orders
    return {
        "is_delivered": is_delivered,
        "delivery_details": {
            "order_id": order_id,
            "delivered": is_delivered,
            "carrier": "BlueDart" if is_delivered else None,
            "delivered_at": "2024-01-15T10:30:00Z" if is_delivered else None,
        },
    }


def reject_not_delivered_fn(state: ExecutionState) -> dict[str, Any]:
    """Reject refund because order was not delivered."""
    return {
        "rejection_reason": "Refund rejected: order has not been delivered yet.",
    }


def assess_refund_fn(state: ExecutionState) -> dict[str, Any]:
    """Assess the refund amount and determine if escalation is needed."""
    order_id = state.read_field(StateNamespace.INPUT, "order_id")
    # Simulated assessment — in production this queries the order DB
    refund_amounts = {
        "ORD-001": 5000.0,
        "ORD-002": 15000.0,
        "ORD-004": 8000.0,
    }
    amount = refund_amounts.get(order_id, 0.0)
    needs_escalation = amount > 10000.0
    return {
        "refund_amount": amount,
        "needs_escalation": needs_escalation,
    }


def reject_not_approved_fn(state: ExecutionState) -> dict[str, Any]:
    """Reject refund because L2 did not approve."""
    return {
        "approval_rejection_reason": "Refund rejected: L2 approval denied.",
    }


def process_refund_fn(state: ExecutionState) -> dict[str, Any]:
    """Process the refund through the payment gateway."""
    # In production: call payment gateway API
    return {
        "refund_transaction_id": "TXN-REF-20240115-001",
    }


def notify_customer_fn(state: ExecutionState) -> dict[str, Any]:
    """Send notification to the customer."""
    # In production: call notification service
    return {
        "notification_sent": True,
    }


# ── Scenario Runner ──────────────────────────────────────────────────

def build_refund_orchestrator() -> Orchestrator:
    """Build a fully configured orchestrator for the refund flow."""
    orchestrator = Orchestrator()

    # Load SOP
    orchestrator.load_sop(REFUND_SOP_TEXT, "Refund SOP", "1.0.0")

    # Compile workflow
    orchestrator.compile_workflow(REFUND_WORKFLOW_JSON)

    # Register node implementations
    orchestrator.register_node("check-delivery", check_delivery_fn)
    orchestrator.register_node("reject-not-delivered", reject_not_delivered_fn)
    orchestrator.register_node("assess-refund", assess_refund_fn)
    orchestrator.register_node("reject-not-approved", reject_not_approved_fn)
    orchestrator.register_node("process-refund", process_refund_fn)
    orchestrator.register_node("notify-customer", notify_customer_fn)

    return orchestrator


def run_scenario_small_refund() -> dict[str, Any]:
    """
    Scenario 1: Small refund (₹5,000) — no escalation needed.
    Order ORD-001 is delivered, amount < ₹10,000.
    Expected: straight-through processing with notification.
    """
    orchestrator = build_refund_orchestrator()
    trace = orchestrator.execute(
        inputs={"order_id": "ORD-001"},
        execution_id="exec-small-refund-001",
    )
    return orchestrator.replay("exec-small-refund-001") or {}


def run_scenario_large_refund_approved() -> dict[str, Any]:
    """
    Scenario 2: Large refund (₹15,000) — requires L2 approval.
    Order ORD-002, amount > ₹10,000.
    Expected: pauses at L2 approval, then completes after approval.
    """
    orchestrator = build_refund_orchestrator()

    # First execution — will pause at L2 approval
    trace = orchestrator.execute(
        inputs={"order_id": "ORD-002"},
        execution_id="exec-large-refund-001",
    )

    # Simulate L2 approving
    human_decision = HumanDecision(
        execution_id="exec-large-refund-001",
        node_id="l2-approval",
        reviewer_id="reviewer-jane-doe",
        decisions={"approved": True},
        notes="Refund justified — customer complaint validated.",
    )

    # Resume execution
    resume_trace = orchestrator.resume_execution(
        "exec-large-refund-001", human_decision,
    )

    return orchestrator.replay("exec-large-refund-001") or {}


def run_scenario_not_delivered() -> dict[str, Any]:
    """
    Scenario 3: Order not delivered — refund rejected.
    Order ORD-003 has not been delivered.
    Expected: rejected at delivery gate.
    """
    orchestrator = build_refund_orchestrator()
    trace = orchestrator.execute(
        inputs={"order_id": "ORD-003"},
        execution_id="exec-not-delivered-001",
    )
    return orchestrator.replay("exec-not-delivered-001") or {}


if __name__ == "__main__":
    import json

    print("=" * 72)
    print("SCENARIO 1: Small Refund (₹5,000) — No Escalation")
    print("=" * 72)
    result = run_scenario_small_refund()
    print(json.dumps(result, indent=2, default=str))

    print("\n" + "=" * 72)
    print("SCENARIO 2: Large Refund (₹15,000) — With L2 Approval")
    print("=" * 72)
    result = run_scenario_large_refund_approved()
    print(json.dumps(result, indent=2, default=str))

    print("\n" + "=" * 72)
    print("SCENARIO 3: Not Delivered — Rejection")
    print("=" * 72)
    result = run_scenario_not_delivered()
    print(json.dumps(result, indent=2, default=str))

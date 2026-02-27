"""
Execution trace models — full audit trail of every workflow execution.

Supports deterministic replay and audit queries.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ExecutionStatus(str, Enum):
    RUNNING = "running"
    PAUSED = "paused"  # Human-in-the-loop
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"  # Guard violation


class ViolationSeverity(str, Enum):
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class ViolationEvent(BaseModel):
    """Structured record of a guard or invariant violation."""

    violation_id: str
    execution_id: str
    node_id: str
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    severity: ViolationSeverity
    violation_type: str
    message: str
    field: str | None = None
    expected: Any = None
    actual: Any = None
    sop_rule_id: str | None = None
    blocked: bool = False


class NodeExecution(BaseModel):
    """Record of a single node's execution within a trace."""

    node_id: str
    node_name: str
    node_type: str
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at: str | None = None
    state_before: dict[str, Any] = Field(default_factory=dict)
    state_after: dict[str, Any] = Field(default_factory=dict)
    decisions_made: dict[str, Any] = Field(default_factory=dict)
    routing_reason: str | None = None
    violations: list[ViolationEvent] = Field(default_factory=list)
    was_blocked: bool = False
    human_input: dict[str, Any] | None = None


class ExecutionTrace(BaseModel):
    """
    Complete execution trace — the full audit log of a workflow run.
    Supports deterministic replay.
    """

    execution_id: str
    workflow_id: str
    workflow_version: str
    tenant_id: str
    graph_version: str
    sop_version: str | None = None
    status: ExecutionStatus = ExecutionStatus.RUNNING
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at: str | None = None
    node_executions: list[NodeExecution] = Field(default_factory=list)
    violations: list[ViolationEvent] = Field(default_factory=list)
    final_state: dict[str, Any] = Field(default_factory=dict)
    paused_at_node: str | None = None
    human_decisions: dict[str, Any] = Field(default_factory=dict)

    def add_node_execution(self, node_exec: NodeExecution) -> None:
        self.node_executions.append(node_exec)
        if node_exec.violations:
            self.violations.extend(node_exec.violations)

    def get_decision_audit(self) -> list[dict[str, Any]]:
        """Return a timeline of all decisions made during execution."""
        audit: list[dict[str, Any]] = []
        for ne in self.node_executions:
            if ne.decisions_made:
                audit.append({
                    "node_id": ne.node_id,
                    "node_name": ne.node_name,
                    "decisions": ne.decisions_made,
                    "timestamp": ne.started_at,
                })
        return audit

    def get_routing_audit(self) -> list[dict[str, Any]]:
        """Return a timeline of all routing decisions."""
        return [
            {
                "node_id": ne.node_id,
                "node_name": ne.node_name,
                "routing_reason": ne.routing_reason,
                "timestamp": ne.started_at,
            }
            for ne in self.node_executions
            if ne.routing_reason
        ]

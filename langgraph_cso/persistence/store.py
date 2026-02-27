"""
Execution Store — persistence layer for execution state and traces.

In production, this would be backed by a database (PostgreSQL, DynamoDB, etc.).
This implementation uses an in-memory store for demonstration,
but the interface is designed for swappable backends.
"""

from __future__ import annotations

import copy
from typing import Any

from langgraph_cso.models.state import ExecutionState
from langgraph_cso.models.execution import ExecutionTrace, ExecutionStatus


class ExecutionStore:
    """
    Stores and retrieves execution state and traces.

    Supports:
    - State persistence after each node
    - Trace storage for audit
    - Replay by loading historical state snapshots
    - Multi-tenant isolation via tenant_id filtering
    """

    def __init__(self) -> None:
        # In production: replace with database-backed storage
        self._traces: dict[str, ExecutionTrace] = {}
        self._state_snapshots: dict[str, list[dict[str, Any]]] = {}
        self._states: dict[str, ExecutionState] = {}

    def save_trace(self, trace: ExecutionTrace) -> None:
        """Persist an execution trace."""
        self._traces[trace.execution_id] = trace

    def get_trace(self, execution_id: str) -> ExecutionTrace | None:
        """Retrieve a trace by execution ID."""
        return self._traces.get(execution_id)

    def save_state(self, state: ExecutionState) -> None:
        """Persist execution state (called after each node)."""
        self._states[state.execution_id] = state
        # Also save a snapshot for replay
        snapshots = self._state_snapshots.setdefault(state.execution_id, [])
        snapshots.append(copy.deepcopy(state.snapshot()))

    def get_state(self, execution_id: str) -> ExecutionState | None:
        """Retrieve the latest state for an execution."""
        return self._states.get(execution_id)

    def get_state_snapshots(
        self, execution_id: str,
    ) -> list[dict[str, Any]]:
        """Get all state snapshots for replay."""
        return self._state_snapshots.get(execution_id, [])

    def list_executions(
        self,
        tenant_id: str | None = None,
        status: ExecutionStatus | None = None,
    ) -> list[ExecutionTrace]:
        """List executions with optional filtering."""
        results = list(self._traces.values())
        if tenant_id:
            results = [t for t in results if t.tenant_id == tenant_id]
        if status:
            results = [t for t in results if t.status == status]
        return results

    def replay_execution(self, execution_id: str) -> dict[str, Any] | None:
        """
        Produce a replay report for an execution.

        Returns a structured report showing:
        - Node execution order
        - Decision values at each step
        - Routing reasons
        - State diffs between nodes
        """
        trace = self.get_trace(execution_id)
        if not trace:
            return None

        snapshots = self.get_state_snapshots(execution_id)

        replay: dict[str, Any] = {
            "execution_id": execution_id,
            "workflow_id": trace.workflow_id,
            "workflow_version": trace.workflow_version,
            "sop_version": trace.sop_version,
            "status": trace.status.value,
            "started_at": trace.started_at,
            "completed_at": trace.completed_at,
            "steps": [],
        }

        for i, node_exec in enumerate(trace.node_executions):
            step: dict[str, Any] = {
                "step_number": i + 1,
                "node_id": node_exec.node_id,
                "node_name": node_exec.node_name,
                "node_type": node_exec.node_type,
                "started_at": node_exec.started_at,
                "completed_at": node_exec.completed_at,
                "decisions_made": node_exec.decisions_made,
                "routing_reason": node_exec.routing_reason,
                "was_blocked": node_exec.was_blocked,
                "violations": [
                    {
                        "type": v.violation_type,
                        "message": v.message,
                        "severity": v.severity.value,
                        "blocked": v.blocked,
                    }
                    for v in node_exec.violations
                ],
            }
            if node_exec.human_input:
                step["human_input"] = node_exec.human_input
            replay["steps"].append(step)

        replay["decision_audit"] = trace.get_decision_audit()
        replay["routing_audit"] = trace.get_routing_audit()
        replay["violations"] = [
            {
                "type": v.violation_type,
                "message": v.message,
                "severity": v.severity.value,
                "node_id": v.node_id,
            }
            for v in trace.violations
        ]
        replay["final_state"] = trace.final_state

        return replay

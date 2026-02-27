"""
Human-in-the-loop mechanism.

Supports:
- Pausing the graph at a human node
- Waiting for external structured input
- Resuming with the human decision injected into state
- Timeout handling
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from langgraph_cso.models.state import ExecutionState, StateNamespace
from langgraph_cso.models.execution import ExecutionStatus


class HumanDecision(BaseModel):
    """Structured input from a human reviewer."""

    decision_id: str = Field(
        default_factory=lambda: f"hd_{uuid.uuid4().hex[:12]}"
    )
    execution_id: str
    node_id: str
    reviewer_id: str
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    decisions: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class PausedExecution(BaseModel):
    """Represents a paused execution waiting for human input."""

    execution_id: str
    workflow_id: str
    tenant_id: str
    paused_at_node: str
    paused_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    required_decisions: list[str] = Field(default_factory=list)
    context_for_reviewer: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int | None = None
    state_snapshot: dict[str, Any] = Field(default_factory=dict)


class HumanInTheLoop:
    """
    Manages the pause/resume lifecycle for human-in-the-loop nodes.

    Flow:
    1. Engine reaches a human node
    2. HumanInTheLoop.pause() is called — execution state is persisted
    3. External system (UI, API) collects human decision
    4. HumanInTheLoop.resume() injects decision and continues
    """

    def __init__(self) -> None:
        # In production, this would be backed by a database
        self._paused: dict[str, PausedExecution] = {}

    def pause(
        self,
        state: ExecutionState,
        node_id: str,
        required_decisions: list[str],
        context_for_reviewer: dict[str, Any] | None = None,
        timeout_seconds: int | None = None,
    ) -> PausedExecution:
        """Pause execution and prepare for human input."""
        paused = PausedExecution(
            execution_id=state.execution_id,
            workflow_id=state.workflow_id,
            tenant_id=state.tenant_id,
            paused_at_node=node_id,
            required_decisions=required_decisions,
            context_for_reviewer=context_for_reviewer or {},
            timeout_seconds=timeout_seconds,
            state_snapshot=state.snapshot(),
        )
        self._paused[state.execution_id] = paused
        return paused

    def get_paused(self, execution_id: str) -> PausedExecution | None:
        return self._paused.get(execution_id)

    def resume(
        self,
        execution_id: str,
        human_decision: HumanDecision,
        state: ExecutionState,
    ) -> ExecutionState:
        """
        Resume a paused execution with a human decision.

        Injects the human's decisions into the decisions namespace.
        """
        paused = self._paused.get(execution_id)
        if not paused:
            raise ValueError(
                f"No paused execution found for ID '{execution_id}'"
            )

        # Validate all required decisions are provided
        missing = set(paused.required_decisions) - set(human_decision.decisions.keys())
        if missing:
            raise ValueError(
                f"Missing required decisions: {missing}. "
                f"Required: {paused.required_decisions}"
            )

        # Write human decisions to state
        for field_name, value in human_decision.decisions.items():
            state.write_field(
                StateNamespace.DECISIONS,
                field_name,
                value,
                write_once=True,
            )

        # Clean up
        del self._paused[execution_id]
        return state

    def list_paused(self, tenant_id: str | None = None) -> list[PausedExecution]:
        """List all paused executions, optionally filtered by tenant."""
        results = list(self._paused.values())
        if tenant_id:
            results = [p for p in results if p.tenant_id == tenant_id]
        return results

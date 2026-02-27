"""
Workflow Engine — the main runtime that executes compiled graphs.

Orchestrates:
- Node execution through NodeWrapper
- Conditional routing via decision fields
- Human-in-the-loop pause/resume
- State persistence and snapshots
- Execution tracing for audit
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
)
from langgraph_cso.models.execution import (
    ExecutionTrace,
    NodeExecution,
    ExecutionStatus,
    ViolationEvent,
    ViolationSeverity,
)
from langgraph_cso.compiler.graph_compiler import CompiledGraph
from langgraph_cso.runtime.node_wrapper import NodeWrapper
from langgraph_cso.runtime.human_loop import HumanInTheLoop, HumanDecision


# Type alias for node implementation functions
NodeFunction = Callable[[ExecutionState], dict[str, Any]]


class WorkflowEngine:
    """
    Executes a CompiledGraph with full validation and tracing.

    The engine:
    1. Creates an ExecutionState from the compiled schema
    2. Walks the graph in topological order, following routing
    3. Wraps every node execution with pre/post validation
    4. Pauses at human nodes and waits for external input
    5. Produces a complete ExecutionTrace for audit
    """

    def __init__(
        self,
        compiled_graph: CompiledGraph,
        node_functions: dict[str, NodeFunction],
        human_loop: HumanInTheLoop | None = None,
    ) -> None:
        self.graph = compiled_graph
        self.node_functions = node_functions
        self.human_loop = human_loop or HumanInTheLoop()
        self._node_wrappers: dict[str, NodeWrapper] = {}
        self._build_wrappers()

    def _build_wrappers(self) -> None:
        """Build NodeWrapper for every node in the graph."""
        for node in self.graph.workflow.nodes:
            self._node_wrappers[node.id] = NodeWrapper(
                node_def=node,
                state_schema=self.graph.state_schema,
                sop_manifest=self.graph.sop_manifest,
            )

    def execute(
        self,
        inputs: dict[str, Any],
        tenant_id: str | None = None,
        execution_id: str | None = None,
    ) -> ExecutionTrace:
        """
        Execute the workflow from start to finish (or until pause).

        Args:
            inputs: External inputs to seed the state
            tenant_id: Tenant identifier for multi-tenant isolation
            execution_id: Optional execution ID (generated if not provided)

        Returns:
            ExecutionTrace with full audit trail
        """
        exec_id = execution_id or f"exec_{uuid.uuid4().hex[:16]}"
        t_id = tenant_id or self.graph.workflow.tenant_id

        # Initialize execution state
        state = ExecutionState(
            execution_id=exec_id,
            workflow_id=self.graph.workflow.workflow_id,
            tenant_id=t_id,
            graph_version=self.graph.graph_version,
        )

        # Seed input namespace
        for key, value in inputs.items():
            state.write_field(StateNamespace.INPUT, key, value)

        # Seed meta
        state.write_field(
            StateNamespace.META, "execution_id", exec_id,
        )
        state.write_field(
            StateNamespace.META, "workflow_version", self.graph.workflow.version,
        )
        if self.graph.sop_manifest:
            state.write_field(
                StateNamespace.META, "sop_version", self.graph.sop_manifest.sop_version,
            )

        # Initialize trace
        trace = ExecutionTrace(
            execution_id=exec_id,
            workflow_id=self.graph.workflow.workflow_id,
            workflow_version=self.graph.workflow.version,
            tenant_id=t_id,
            graph_version=self.graph.graph_version,
            sop_version=(
                self.graph.sop_manifest.sop_version
                if self.graph.sop_manifest
                else None
            ),
        )

        # Execute the graph
        current_node_id = self.graph.entry_node
        visited: set[str] = set()
        max_steps = len(self.graph.workflow.nodes) * 2  # Safety bound

        step = 0
        while current_node_id and step < max_steps:
            step += 1

            if current_node_id in visited and current_node_id not in self._get_decision_targets():
                # Prevent infinite loops (decision fan-in is allowed)
                trace.status = ExecutionStatus.FAILED
                trace.violations.append(
                    ViolationEvent(
                        violation_id=f"vio_{uuid.uuid4().hex[:8]}",
                        execution_id=exec_id,
                        node_id=current_node_id,
                        severity=ViolationSeverity.CRITICAL,
                        violation_type="INFINITE_LOOP_DETECTED",
                        message=f"Node '{current_node_id}' visited twice outside decision fan-in",
                        blocked=True,
                    )
                )
                break

            visited.add(current_node_id)
            node_def = self.graph.get_node(current_node_id)

            # Handle human nodes — pause for external input
            if node_def.type == NodeType.HUMAN:
                result = self._handle_human_node(node_def, state, trace)
                if result is None:
                    # Execution is paused
                    trace.status = ExecutionStatus.PAUSED
                    trace.paused_at_node = current_node_id
                    break
                # Human decision was provided inline — continue
                trace.add_node_execution(result)
                if result.was_blocked:
                    trace.status = ExecutionStatus.BLOCKED
                    break

                current_node_id = self._resolve_next_node(current_node_id, state)
                continue

            # Execute non-human node
            node_exec = self._execute_node(current_node_id, state)
            trace.add_node_execution(node_exec)

            if node_exec.was_blocked:
                trace.status = ExecutionStatus.BLOCKED
                break

            # Determine next node
            current_node_id = self._resolve_next_node(current_node_id, state)

        # Finalize trace
        if trace.status == ExecutionStatus.RUNNING:
            trace.status = ExecutionStatus.COMPLETED
        trace.completed_at = datetime.now(timezone.utc).isoformat()
        trace.final_state = state.snapshot()

        return trace

    def resume(
        self,
        execution_id: str,
        human_decision: HumanDecision,
        state: ExecutionState,
    ) -> ExecutionTrace:
        """
        Resume a paused execution after human input.

        Injects the human decision and continues from the paused node.
        """
        paused = self.human_loop.get_paused(execution_id)
        if not paused:
            raise ValueError(f"No paused execution for '{execution_id}'")

        # Inject human decision
        state = self.human_loop.resume(execution_id, human_decision, state)

        # Create a continuation trace
        trace = ExecutionTrace(
            execution_id=execution_id,
            workflow_id=self.graph.workflow.workflow_id,
            workflow_version=self.graph.workflow.version,
            tenant_id=state.tenant_id,
            graph_version=self.graph.graph_version,
            sop_version=(
                self.graph.sop_manifest.sop_version
                if self.graph.sop_manifest
                else None
            ),
        )

        # Record the human decision as a node execution
        human_node_exec = NodeExecution(
            node_id=paused.paused_at_node,
            node_name=self.graph.get_node(paused.paused_at_node).name,
            node_type="human",
            state_before=state.snapshot(),
            decisions_made=human_decision.decisions,
            human_input=human_decision.decisions,
        )
        human_node_exec.completed_at = datetime.now(timezone.utc).isoformat()
        human_node_exec.state_after = state.snapshot()
        trace.add_node_execution(human_node_exec)
        trace.human_decisions.update(human_decision.decisions)

        # Continue from the next node after the paused one
        next_node_id = self._resolve_next_node(paused.paused_at_node, state)
        visited: set[str] = set()
        max_steps = len(self.graph.workflow.nodes) * 2

        step = 0
        while next_node_id and step < max_steps:
            step += 1
            if next_node_id in visited:
                break

            visited.add(next_node_id)
            node_def = self.graph.get_node(next_node_id)

            if node_def.type == NodeType.HUMAN:
                result = self._handle_human_node(node_def, state, trace)
                if result is None:
                    trace.status = ExecutionStatus.PAUSED
                    trace.paused_at_node = next_node_id
                    break
                trace.add_node_execution(result)
                if result.was_blocked:
                    trace.status = ExecutionStatus.BLOCKED
                    break
                next_node_id = self._resolve_next_node(next_node_id, state)
                continue

            node_exec = self._execute_node(next_node_id, state)
            trace.add_node_execution(node_exec)

            if node_exec.was_blocked:
                trace.status = ExecutionStatus.BLOCKED
                break

            next_node_id = self._resolve_next_node(next_node_id, state)

        if trace.status == ExecutionStatus.RUNNING:
            trace.status = ExecutionStatus.COMPLETED
        trace.completed_at = datetime.now(timezone.utc).isoformat()
        trace.final_state = state.snapshot()

        return trace

    def _execute_node(
        self,
        node_id: str,
        state: ExecutionState,
    ) -> NodeExecution:
        """Execute a single node through its wrapper."""
        wrapper = self._node_wrappers[node_id]
        node_fn = self.node_functions.get(node_id)

        if node_fn is None:
            # Decision nodes don't have implementation functions —
            # they are routing-only
            node_def = self.graph.get_node(node_id)
            if node_def.type == NodeType.DECISION:
                node_fn = self._make_decision_passthrough(node_id)
            else:
                raise RuntimeError(
                    f"No implementation function registered for node '{node_id}'"
                )

        return wrapper.execute(state, node_fn)

    def _make_decision_passthrough(self, node_id: str) -> NodeFunction:
        """Decision nodes don't mutate state — they only route."""
        def passthrough(state: ExecutionState) -> dict[str, Any]:
            return {}
        return passthrough

    def _resolve_next_node(
        self,
        current_node_id: str,
        state: ExecutionState,
    ) -> str | None:
        """Determine the next node based on routing rules."""
        node_def = self.graph.get_node(current_node_id)

        # Decision nodes use conditional routing
        if node_def.type == NodeType.DECISION:
            routing_table = self.graph.get_routing_table(current_node_id)
            if routing_table:
                decision_field = node_def.config.decision_field
                if decision_field:
                    value = state.read_field(StateNamespace.DECISIONS, decision_field)
                    if value is True and "true" in routing_table:
                        return routing_table["true"]
                    elif value is False and "false" in routing_table:
                        return routing_table["false"]
                    elif "default" in routing_table:
                        return routing_table["default"]
            return None

        # Non-decision nodes: follow the single outgoing edge
        if self.graph.is_terminal(current_node_id):
            return None

        next_nodes = self.graph.get_next_nodes(current_node_id)
        if next_nodes:
            return next_nodes[0]
        return None

    def _handle_human_node(
        self,
        node_def: NodeDefinition,
        state: ExecutionState,
        trace: ExecutionTrace,
    ) -> NodeExecution | None:
        """
        Handle a human node — pause execution.

        Returns None to indicate the execution should pause.
        Returns NodeExecution if the human decision was provided inline.
        """
        required_decisions = [out.name for out in node_def.declared_outputs]
        context = {
            "node_name": node_def.name,
            "required_decisions": required_decisions,
            "current_state": state.snapshot(),
        }
        if node_def.config.human_prompt_template:
            context["prompt"] = node_def.config.human_prompt_template

        self.human_loop.pause(
            state=state,
            node_id=node_def.id,
            required_decisions=required_decisions,
            context_for_reviewer=context,
            timeout_seconds=node_def.config.human_timeout_seconds,
        )
        return None

    def _get_decision_targets(self) -> set[str]:
        """Get all nodes that are targets of decision routing."""
        targets: set[str] = set()
        for routing_table in self.graph.decision_routing.values():
            targets.update(routing_table.values())
        return targets

"""
Graph Compiler — wires a validated WorkflowDefinition into a LangGraph StateGraph.

This is the bridge between the canvas model and the LangGraph runtime.
It produces a compiled graph that is ready for execution.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from langgraph_cso.models.workflow import (
    WorkflowDefinition,
    NodeDefinition,
    NodeType,
)
from langgraph_cso.models.state import CompiledStateSchema
from langgraph_cso.models.sop import SOPManifest
from langgraph_cso.compiler.errors import (
    CompilationError,
    IllegalRoutingError,
    SOPViolationError,
    CycleDetectedError,
)


class CompiledGraph:
    """
    The output of the GraphCompiler — a fully validated, wired graph
    ready for the LangGraph runtime.
    """

    def __init__(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
        node_order: list[str],
        adjacency: dict[str, list[str]],
        decision_routing: dict[str, dict[str, str]],
        entry_node: str,
        terminal_nodes: set[str],
        sop_manifest: SOPManifest | None = None,
    ) -> None:
        self.workflow = workflow
        self.state_schema = state_schema
        self.node_order = node_order
        self.adjacency = adjacency
        self.decision_routing = decision_routing
        self.entry_node = entry_node
        self.terminal_nodes = terminal_nodes
        self.sop_manifest = sop_manifest
        self.graph_version = f"{workflow.workflow_id}:{workflow.version}"
        self._node_map = {n.id: n for n in workflow.nodes}

    def get_node(self, node_id: str) -> NodeDefinition:
        return self._node_map[node_id]

    def get_next_nodes(self, node_id: str) -> list[str]:
        return self.adjacency.get(node_id, [])

    def get_routing_table(self, node_id: str) -> dict[str, str] | None:
        return self.decision_routing.get(node_id)

    def is_terminal(self, node_id: str) -> bool:
        return node_id in self.terminal_nodes


class GraphCompiler:
    """
    Compiles a WorkflowDefinition + CompiledStateSchema into a CompiledGraph.

    Performs structural validation:
    - Routing only on decision fields
    - No illegal cycles
    - SOP mandatory nodes present
    - SOP locked edges present
    - Entry and terminal nodes identified
    """

    def __init__(self, sop_manifest: SOPManifest | None = None) -> None:
        self.sop_manifest = sop_manifest

    def compile(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
    ) -> CompiledGraph:
        node_map = {n.id: n for n in workflow.nodes}
        adjacency = self._build_adjacency(workflow)
        decision_routing = self._build_decision_routing(workflow, node_map, state_schema)

        # Validate topological ordering FIRST (detect cycles before anything else)
        node_order = self._topological_sort(workflow, adjacency)

        # Identify entry node (no incoming edges)
        targets = {e.target_id for e in workflow.edges}
        sources = {e.source_id for e in workflow.edges}
        entry_candidates = [n.id for n in workflow.nodes if n.id not in targets]
        if not entry_candidates:
            raise CompilationError("No entry node found — every node has incoming edges")
        if len(entry_candidates) > 1:
            raise CompilationError(
                f"Multiple entry nodes found: {entry_candidates}. "
                f"Workflow must have exactly one entry point."
            )
        entry_node = entry_candidates[0]

        # Identify terminal nodes (no outgoing edges)
        terminal_nodes = {n.id for n in workflow.nodes if n.id not in sources}
        if not terminal_nodes:
            raise CompilationError("No terminal nodes found — possible infinite loop")

        # Validate routing legality
        self._validate_routing(workflow, state_schema, node_map)

        # Validate SOP constraints
        if self.sop_manifest:
            self._validate_sop_constraints(workflow, adjacency)

        return CompiledGraph(
            workflow=workflow,
            state_schema=state_schema,
            node_order=node_order,
            adjacency=adjacency,
            decision_routing=decision_routing,
            entry_node=entry_node,
            terminal_nodes=terminal_nodes,
            sop_manifest=self.sop_manifest,
        )

    def _build_adjacency(
        self, workflow: WorkflowDefinition,
    ) -> dict[str, list[str]]:
        adj: dict[str, list[str]] = defaultdict(list)
        for edge in workflow.edges:
            if edge.target_id not in adj[edge.source_id]:
                adj[edge.source_id].append(edge.target_id)
        return dict(adj)

    def _build_decision_routing(
        self,
        workflow: WorkflowDefinition,
        node_map: dict[str, NodeDefinition],
        state_schema: CompiledStateSchema,
    ) -> dict[str, dict[str, str]]:
        """Build routing tables for decision nodes."""
        routing: dict[str, dict[str, str]] = {}
        for node in workflow.nodes:
            if node.type == NodeType.DECISION:
                config = node.config
                if not config.decision_field:
                    raise CompilationError(
                        f"Decision node '{node.id}' has no decision_field configured",
                        node_id=node.id,
                    )
                table: dict[str, str] = {}
                if config.true_target:
                    table["true"] = config.true_target
                if config.false_target:
                    table["false"] = config.false_target
                if config.default_target:
                    table["default"] = config.default_target
                elif not config.false_target:
                    raise CompilationError(
                        f"Decision node '{node.id}' must have either a false_target "
                        f"or a default_target to ensure deterministic routing",
                        node_id=node.id,
                    )
                routing[node.id] = table
        return routing

    def _validate_routing(
        self,
        workflow: WorkflowDefinition,
        state_schema: CompiledStateSchema,
        node_map: dict[str, NodeDefinition],
    ) -> None:
        """Ensure all routing is based on decision fields only."""
        decision_field_names = {
            f.name for f in state_schema.get_decision_fields()
        }
        for node in workflow.nodes:
            if node.type == NodeType.DECISION:
                field = node.config.decision_field
                if field and field not in decision_field_names:
                    raise IllegalRoutingError(
                        f"Decision node '{node.id}' routes on field '{field}' "
                        f"which is NOT a decision field. Routing is only allowed "
                        f"on fields in the 'decisions' namespace. "
                        f"Available decision fields: {decision_field_names}",
                        node_id=node.id,
                    )

    def _topological_sort(
        self,
        workflow: WorkflowDefinition,
        adjacency: dict[str, list[str]],
    ) -> list[str]:
        """
        Topological sort with cycle detection.
        Decision branches can create DAG-legal fan-in, but true cycles
        are forbidden.
        """
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n.id: WHITE for n in workflow.nodes}
        order: list[str] = []
        # Track which nodes are decision targets to allow re-convergence
        decision_targets: set[str] = set()
        for node in workflow.nodes:
            if node.type == NodeType.DECISION:
                for target_id in adjacency.get(node.id, []):
                    decision_targets.add(target_id)

        def dfs(node_id: str) -> None:
            if color[node_id] == GRAY:
                raise CycleDetectedError(
                    f"Cycle detected involving node '{node_id}'. "
                    f"Workflows must be directed acyclic graphs."
                )
            if color[node_id] == BLACK:
                return
            color[node_id] = GRAY
            for neighbor in adjacency.get(node_id, []):
                dfs(neighbor)
            color[node_id] = BLACK
            order.append(node_id)

        for node in workflow.nodes:
            if color[node.id] == WHITE:
                dfs(node.id)

        order.reverse()
        return order

    def _validate_sop_constraints(
        self,
        workflow: WorkflowDefinition,
        adjacency: dict[str, list[str]],
    ) -> None:
        """Validate SOP mandatory nodes and locked edges."""
        if not self.sop_manifest:
            return

        node_names = {n.name.lower() for n in workflow.nodes}
        node_name_to_id = {n.name.lower(): n.id for n in workflow.nodes}

        # Check mandatory nodes
        for mandatory in self.sop_manifest.mandatory_nodes:
            if mandatory.node_name.lower() not in node_names:
                raise SOPViolationError(
                    f"SOP requires mandatory node '{mandatory.node_name}' "
                    f"(rule: {mandatory.sop_rule_id}): {mandatory.description}. "
                    f"This node must be present in the workflow."
                )

        # Check locked edges
        for locked in self.sop_manifest.locked_edges:
            source_id = node_name_to_id.get(locked.source_node_name.lower())
            target_id = node_name_to_id.get(locked.target_node_name.lower())
            if source_id and target_id:
                targets = adjacency.get(source_id, [])
                if target_id not in targets:
                    raise SOPViolationError(
                        f"SOP requires edge from '{locked.source_node_name}' to "
                        f"'{locked.target_node_name}' (rule: {locked.sop_rule_id}): "
                        f"{locked.description}. This edge must be present."
                    )

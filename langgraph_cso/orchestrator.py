"""
Orchestrator — the top-level API for building and executing workflows.

This is the main entry point for the system. It coordinates:
1. Workflow validation (JSON schema + structural)
2. SOP ingestion and enforcement
3. State compilation
4. Graph compilation
5. Runtime execution
6. Persistence and audit
"""

from __future__ import annotations

from typing import Any, Callable

import jsonschema

from langgraph_cso.models.workflow import WorkflowDefinition
from langgraph_cso.models.state import CompiledStateSchema, ExecutionState
from langgraph_cso.models.sop import SOPManifest
from langgraph_cso.models.execution import ExecutionTrace
from langgraph_cso.schemas.workflow_schema import WORKFLOW_JSON_SCHEMA
from langgraph_cso.compiler.state_compiler import StateCompiler
from langgraph_cso.compiler.graph_compiler import GraphCompiler, CompiledGraph
from langgraph_cso.compiler.errors import CompilationError
from langgraph_cso.validation.validator import WorkflowValidator, ValidationResult
from langgraph_cso.sop.engine import SOPIngestionEngine
from langgraph_cso.runtime.engine import WorkflowEngine, NodeFunction
from langgraph_cso.runtime.human_loop import HumanInTheLoop, HumanDecision
from langgraph_cso.guards.runtime_guards import RuntimeGuardLayer
from langgraph_cso.persistence.store import ExecutionStore


class Orchestrator:
    """
    Top-level API for the LangGraph Customer Service Orchestration system.

    Usage:
        orchestrator = Orchestrator()

        # Optionally load SOP
        orchestrator.load_sop(sop_text, "Refund SOP", "1.0.0")

        # Compile workflow
        compiled = orchestrator.compile_workflow(workflow_json)

        # Register node implementations
        orchestrator.register_node("check-delivery", check_delivery_fn)

        # Execute
        trace = orchestrator.execute({"order_id": "123", ...})

        # Audit
        replay = orchestrator.replay(trace.execution_id)
    """

    def __init__(self) -> None:
        self.sop_manifest: SOPManifest | None = None
        self.compiled_graph: CompiledGraph | None = None
        self.state_schema: CompiledStateSchema | None = None
        self.guard_layer: RuntimeGuardLayer | None = None
        self.store = ExecutionStore()
        self.human_loop = HumanInTheLoop()
        self._node_functions: dict[str, NodeFunction] = {}
        self._engine: WorkflowEngine | None = None

    def load_sop(
        self,
        sop_text: str,
        sop_name: str,
        sop_version: str,
    ) -> SOPManifest:
        """
        Parse and load an SOP document.

        Returns the parsed manifest for inspection.
        The manifest is stored and used during compilation.
        """
        engine = SOPIngestionEngine()
        self.sop_manifest = engine.parse(sop_text, sop_name, sop_version)
        return self.sop_manifest

    def validate_workflow_json(self, workflow_json: dict[str, Any]) -> None:
        """
        Validate raw workflow JSON against the schema.

        Raises jsonschema.ValidationError on failure.
        """
        jsonschema.validate(instance=workflow_json, schema=WORKFLOW_JSON_SCHEMA)

    def compile_workflow(
        self,
        workflow_input: dict[str, Any] | WorkflowDefinition,
    ) -> CompiledGraph:
        """
        Full compilation pipeline:
        1. Parse workflow definition
        2. Compile state schema
        3. Validate (compile-time checks)
        4. Compile graph
        5. Set up guards

        Raises CompilationError on any failure.
        """
        # Parse
        if isinstance(workflow_input, dict):
            workflow = WorkflowDefinition(**workflow_input)
        else:
            workflow = workflow_input

        # Attach SOP version
        if self.sop_manifest:
            workflow.sop_version = self.sop_manifest.sop_version

        # Compile state
        state_compiler = StateCompiler(sop_manifest=self.sop_manifest)
        self.state_schema = state_compiler.compile(workflow)

        # Validate
        validator = WorkflowValidator(sop_manifest=self.sop_manifest)
        result = validator.validate(workflow, self.state_schema)
        result.raise_if_invalid()

        # Compile graph
        graph_compiler = GraphCompiler(sop_manifest=self.sop_manifest)
        self.compiled_graph = graph_compiler.compile(workflow, self.state_schema)

        # Set up guards
        self.guard_layer = RuntimeGuardLayer(
            state_schema=self.state_schema,
            sop_manifest=self.sop_manifest,
        )

        return self.compiled_graph

    def register_node(self, node_id: str, fn: NodeFunction) -> None:
        """Register an implementation function for a node."""
        self._node_functions[node_id] = fn
        # Rebuild engine if graph is compiled
        if self.compiled_graph:
            self._engine = WorkflowEngine(
                compiled_graph=self.compiled_graph,
                node_functions=self._node_functions,
                human_loop=self.human_loop,
            )

    def execute(
        self,
        inputs: dict[str, Any],
        tenant_id: str | None = None,
        execution_id: str | None = None,
    ) -> ExecutionTrace:
        """
        Execute the compiled workflow.

        Returns an ExecutionTrace for audit.
        Persists state and trace in the store.
        """
        if not self.compiled_graph:
            raise RuntimeError("No workflow compiled. Call compile_workflow() first.")

        if not self._engine:
            self._engine = WorkflowEngine(
                compiled_graph=self.compiled_graph,
                node_functions=self._node_functions,
                human_loop=self.human_loop,
            )

        trace = self._engine.execute(
            inputs=inputs,
            tenant_id=tenant_id,
            execution_id=execution_id,
        )

        # Persist
        self.store.save_trace(trace)
        return trace

    def resume_execution(
        self,
        execution_id: str,
        human_decision: HumanDecision,
    ) -> ExecutionTrace:
        """Resume a paused execution with a human decision."""
        if not self._engine:
            raise RuntimeError("No engine initialized.")

        # Retrieve the persisted state
        state = self.store.get_state(execution_id)
        if not state:
            # Reconstruct from trace
            trace = self.store.get_trace(execution_id)
            if not trace or not trace.final_state:
                raise ValueError(f"No state found for execution '{execution_id}'")
            state = ExecutionState(
                execution_id=execution_id,
                workflow_id=trace.workflow_id,
                tenant_id=trace.tenant_id,
                graph_version=trace.graph_version,
                input=trace.final_state.get("input", {}),
                context=trace.final_state.get("context", {}),
                working=trace.final_state.get("working", {}),
                decisions=trace.final_state.get("decisions", {}),
                outputs=trace.final_state.get("outputs", {}),
                meta=trace.final_state.get("meta", {}),
            )

        trace = self._engine.resume(execution_id, human_decision, state)
        self.store.save_trace(trace)
        return trace

    def replay(self, execution_id: str) -> dict[str, Any] | None:
        """Replay an execution for audit."""
        return self.store.replay_execution(execution_id)

    def get_sop_explanation(self) -> dict[str, Any] | None:
        """
        Return a human-readable explanation of the loaded SOP constraints.
        Used by the UI to explain locked steps.
        """
        if not self.sop_manifest:
            return None

        return {
            "sop_name": self.sop_manifest.sop_name,
            "sop_version": self.sop_manifest.sop_version,
            "rules": [
                {
                    "rule_id": r.rule_id,
                    "type": r.rule_type.value,
                    "description": r.description,
                    "severity": r.severity,
                }
                for r in self.sop_manifest.rules
            ],
            "mandatory_nodes": [
                {
                    "name": n.node_name,
                    "type": n.node_type,
                    "description": n.description,
                    "reason": f"Required by SOP rule {n.sop_rule_id}",
                }
                for n in self.sop_manifest.mandatory_nodes
            ],
            "locked_edges": [
                {
                    "from": e.source_node_name,
                    "to": e.target_node_name,
                    "description": e.description,
                }
                for e in self.sop_manifest.locked_edges
            ],
            "invariants": [
                {
                    "id": inv.invariant_id,
                    "description": inv.description,
                    "type": inv.invariant_type,
                }
                for inv in self.sop_manifest.state_invariants
            ],
        }

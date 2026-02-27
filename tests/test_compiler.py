"""Tests for the State Compiler and Graph Compiler."""

import pytest

from langgraph_cso.models.workflow import (
    WorkflowDefinition,
    NodeDefinition,
    NodeType,
    EdgeDefinition,
    DeclaredField,
    FieldType,
    NodeConfig,
)
from langgraph_cso.models.state import StateNamespace
from langgraph_cso.compiler.state_compiler import StateCompiler
from langgraph_cso.compiler.graph_compiler import GraphCompiler
from langgraph_cso.compiler.errors import (
    MissingDependencyError,
    MultipleWriterError,
    IllegalRoutingError,
    CompilationError,
    CycleDetectedError,
)


def _make_workflow(**overrides) -> WorkflowDefinition:
    """Helper to build a minimal valid workflow."""
    defaults = {
        "workflow_id": "test-wf",
        "workflow_name": "Test Workflow",
        "tenant_id": "tenant-1",
        "nodes": [
            NodeDefinition(id="start", name="Start", type=NodeType.AGENT),
        ],
        "edges": [],
    }
    defaults.update(overrides)
    return WorkflowDefinition(**defaults)


class TestStateCompiler:
    def test_meta_fields_always_present(self):
        wf = _make_workflow()
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        meta_names = {
            f.name for f in schema.get_namespace_fields(StateNamespace.META)
        }
        assert "execution_id" in meta_names
        assert "workflow_version" in meta_names
        assert "current_node" in meta_names

    def test_external_inputs_classified_to_input_namespace(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="start",
                    name="Start",
                    type=NodeType.AGENT,
                    declared_inputs=[
                        DeclaredField(name="order_id", field_type=FieldType.STRING),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        field = schema.get_field(StateNamespace.INPUT, "order_id")
        assert field is not None
        assert field.field_type == "str"

    def test_agent_boolean_output_classified_as_decision(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="checker",
                    name="Checker",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="is_valid", field_type=FieldType.BOOLEAN),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        field = schema.get_field(StateNamespace.DECISIONS, "is_valid")
        assert field is not None
        assert field.write_once is True

    def test_agent_string_output_classified_as_working(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="worker",
                    name="Worker",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="summary", field_type=FieldType.STRING),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        field = schema.get_field(StateNamespace.WORKING, "summary")
        assert field is not None

    def test_tool_output_classified_as_context(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="tool1",
                    name="Tool",
                    type=NodeType.TOOL,
                    declared_outputs=[
                        DeclaredField(name="api_result", field_type=FieldType.OBJECT),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        field = schema.get_field(StateNamespace.CONTEXT, "api_result")
        assert field is not None

    def test_human_output_classified_as_decision(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="human1",
                    name="Reviewer",
                    type=NodeType.HUMAN,
                    declared_outputs=[
                        DeclaredField(name="approved", field_type=FieldType.BOOLEAN),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        field = schema.get_field(StateNamespace.DECISIONS, "approved")
        assert field is not None
        assert field.write_once is True

    def test_missing_dependency_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="consumer",
                    name="Consumer",
                    type=NodeType.AGENT,
                    declared_inputs=[
                        DeclaredField(
                            name="x",
                            field_type=FieldType.STRING,
                            source_node_id="nonexistent",
                            source_field="y",
                        ),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        with pytest.raises(MissingDependencyError):
            compiler.compile(wf)

    def test_multiple_decision_writers_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="a1",
                    name="Agent1",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="approved", field_type=FieldType.BOOLEAN),
                    ],
                ),
                NodeDefinition(
                    id="a2",
                    name="Agent2",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="approved", field_type=FieldType.BOOLEAN),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        with pytest.raises(MultipleWriterError):
            compiler.compile(wf)


class TestGraphCompiler:
    def test_entry_and_terminal_nodes_identified(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(id="a", name="A", type=NodeType.AGENT),
                NodeDefinition(id="b", name="B", type=NodeType.TOOL),
            ],
            edges=[EdgeDefinition(source_id="a", target_id="b")],
        )
        state_compiler = StateCompiler()
        schema = state_compiler.compile(wf)
        graph_compiler = GraphCompiler()
        graph = graph_compiler.compile(wf, schema)
        assert graph.entry_node == "a"
        assert "b" in graph.terminal_nodes

    def test_multiple_entry_nodes_rejected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(id="a", name="A", type=NodeType.AGENT),
                NodeDefinition(id="b", name="B", type=NodeType.AGENT),
            ],
            edges=[],
        )
        state_compiler = StateCompiler()
        schema = state_compiler.compile(wf)
        graph_compiler = GraphCompiler()
        with pytest.raises(CompilationError, match="Multiple entry nodes"):
            graph_compiler.compile(wf, schema)

    def test_decision_routing_table_built(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="check",
                    name="Check",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="is_valid", field_type=FieldType.BOOLEAN),
                    ],
                ),
                NodeDefinition(
                    id="gate",
                    name="Gate",
                    type=NodeType.DECISION,
                    config=NodeConfig(
                        decision_field="is_valid",
                        true_target="yes-path",
                        false_target="no-path",
                    ),
                ),
                NodeDefinition(id="yes-path", name="Yes", type=NodeType.TOOL),
                NodeDefinition(id="no-path", name="No", type=NodeType.TOOL),
            ],
            edges=[
                EdgeDefinition(source_id="check", target_id="gate"),
                EdgeDefinition(source_id="gate", target_id="yes-path", condition="true"),
                EdgeDefinition(source_id="gate", target_id="no-path", condition="false"),
            ],
        )
        state_compiler = StateCompiler()
        schema = state_compiler.compile(wf)
        graph_compiler = GraphCompiler()
        graph = graph_compiler.compile(wf, schema)
        routing = graph.get_routing_table("gate")
        assert routing is not None
        assert routing["true"] == "yes-path"
        assert routing["false"] == "no-path"

    def test_illegal_routing_on_non_decision_field(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="worker",
                    name="Worker",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="summary", field_type=FieldType.STRING),
                    ],
                ),
                NodeDefinition(
                    id="gate",
                    name="Gate",
                    type=NodeType.DECISION,
                    config=NodeConfig(
                        decision_field="summary",  # NOT a decision field
                        true_target="next",
                        false_target="other",
                    ),
                ),
                NodeDefinition(id="next", name="Next", type=NodeType.TOOL),
                NodeDefinition(id="other", name="Other", type=NodeType.TOOL),
            ],
            edges=[
                EdgeDefinition(source_id="worker", target_id="gate"),
                EdgeDefinition(source_id="gate", target_id="next"),
                EdgeDefinition(source_id="gate", target_id="other"),
            ],
        )
        state_compiler = StateCompiler()
        schema = state_compiler.compile(wf)
        graph_compiler = GraphCompiler()
        with pytest.raises(IllegalRoutingError):
            graph_compiler.compile(wf, schema)

    def test_cycle_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(id="a", name="A", type=NodeType.AGENT),
                NodeDefinition(id="b", name="B", type=NodeType.AGENT),
            ],
            edges=[
                EdgeDefinition(source_id="a", target_id="b"),
                EdgeDefinition(source_id="b", target_id="a"),
            ],
        )
        state_compiler = StateCompiler()
        schema = state_compiler.compile(wf)
        graph_compiler = GraphCompiler()
        with pytest.raises(CycleDetectedError):
            graph_compiler.compile(wf, schema)

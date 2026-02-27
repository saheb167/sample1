"""Tests for data models — workflow, state, SOP, execution."""

import pytest
from pydantic import ValidationError

from langgraph_cso.models.workflow import (
    WorkflowDefinition,
    NodeDefinition,
    NodeType,
    EdgeDefinition,
    DeclaredField,
    FieldType,
    NodeConfig,
)
from langgraph_cso.models.state import (
    ExecutionState,
    StateNamespace,
    WriteOnceViolation,
)


class TestNodeDefinition:
    def test_valid_node(self):
        node = NodeDefinition(
            id="my-node",
            name="My Node",
            type=NodeType.AGENT,
            declared_outputs=[
                DeclaredField(name="result", field_type=FieldType.STRING),
            ],
        )
        assert node.id == "my-node"
        assert node.type == NodeType.AGENT

    def test_invalid_node_id_uppercase(self):
        with pytest.raises(ValidationError):
            NodeDefinition(id="MyNode", name="X", type=NodeType.AGENT)

    def test_invalid_node_id_starts_with_number(self):
        with pytest.raises(ValidationError):
            NodeDefinition(id="1node", name="X", type=NodeType.AGENT)

    def test_duplicate_output_names_rejected(self):
        with pytest.raises(ValidationError, match="unique"):
            NodeDefinition(
                id="n",
                name="N",
                type=NodeType.AGENT,
                declared_outputs=[
                    DeclaredField(name="x", field_type=FieldType.STRING),
                    DeclaredField(name="x", field_type=FieldType.INTEGER),
                ],
            )

    def test_declared_field_source_pair_validation(self):
        with pytest.raises(ValidationError):
            DeclaredField(
                name="x",
                field_type=FieldType.STRING,
                source_node_id="node1",
                # Missing source_field
            )


class TestWorkflowDefinition:
    def test_valid_workflow(self):
        wf = WorkflowDefinition(
            workflow_id="wf1",
            workflow_name="Test",
            tenant_id="t1",
            nodes=[
                NodeDefinition(id="n1", name="N1", type=NodeType.AGENT),
            ],
        )
        assert wf.workflow_id == "wf1"

    def test_duplicate_node_ids_rejected(self):
        with pytest.raises(ValidationError, match="unique"):
            WorkflowDefinition(
                workflow_id="wf1",
                workflow_name="Test",
                tenant_id="t1",
                nodes=[
                    NodeDefinition(id="n1", name="N1", type=NodeType.AGENT),
                    NodeDefinition(id="n1", name="N2", type=NodeType.TOOL),
                ],
            )

    def test_edge_references_invalid_node(self):
        with pytest.raises(ValidationError, match="does not reference"):
            WorkflowDefinition(
                workflow_id="wf1",
                workflow_name="Test",
                tenant_id="t1",
                nodes=[
                    NodeDefinition(id="n1", name="N1", type=NodeType.AGENT),
                ],
                edges=[
                    EdgeDefinition(source_id="n1", target_id="nonexistent"),
                ],
            )

    def test_reserved_output_name_rejected(self):
        with pytest.raises(ValidationError, match="reserved"):
            WorkflowDefinition(
                workflow_id="wf1",
                workflow_name="Test",
                tenant_id="t1",
                nodes=[
                    NodeDefinition(
                        id="n1",
                        name="N1",
                        type=NodeType.AGENT,
                        declared_outputs=[
                            DeclaredField(name="state", field_type=FieldType.STRING),
                        ],
                    ),
                ],
            )


class TestExecutionState:
    def test_write_and_read(self):
        state = ExecutionState(
            execution_id="e1",
            workflow_id="w1",
            tenant_id="t1",
            graph_version="v1",
        )
        state.write_field(StateNamespace.INPUT, "order_id", "ORD-001")
        assert state.read_field(StateNamespace.INPUT, "order_id") == "ORD-001"

    def test_write_once_enforcement(self):
        state = ExecutionState(
            execution_id="e1",
            workflow_id="w1",
            tenant_id="t1",
            graph_version="v1",
        )
        state.write_field(
            StateNamespace.DECISIONS, "approved", True, write_once=True,
        )
        with pytest.raises(WriteOnceViolation):
            state.write_field(
                StateNamespace.DECISIONS, "approved", False, write_once=True,
            )

    def test_snapshot_immutability(self):
        state = ExecutionState(
            execution_id="e1",
            workflow_id="w1",
            tenant_id="t1",
            graph_version="v1",
        )
        state.write_field(StateNamespace.INPUT, "x", "hello")
        snap = state.snapshot()
        state.write_field(StateNamespace.INPUT, "x", "world")
        assert snap["input"]["x"] == "hello"
        assert state.read_field(StateNamespace.INPUT, "x") == "world"

    def test_namespace_isolation(self):
        state = ExecutionState(
            execution_id="e1",
            workflow_id="w1",
            tenant_id="t1",
            graph_version="v1",
        )
        state.write_field(StateNamespace.INPUT, "x", 1)
        state.write_field(StateNamespace.CONTEXT, "y", 2)
        assert state.read_field(StateNamespace.INPUT, "y") is None
        assert state.read_field(StateNamespace.CONTEXT, "x") is None

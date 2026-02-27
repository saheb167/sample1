"""Tests for the Validation Layer."""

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
from langgraph_cso.compiler.state_compiler import StateCompiler
from langgraph_cso.validation.validator import WorkflowValidator


def _make_workflow(**overrides) -> WorkflowDefinition:
    defaults = {
        "workflow_id": "test-wf",
        "workflow_name": "Test",
        "tenant_id": "t1",
        "nodes": [
            NodeDefinition(id="start", name="Start", type=NodeType.AGENT),
        ],
        "edges": [],
    }
    defaults.update(overrides)
    return WorkflowDefinition(**defaults)


class TestWorkflowValidator:
    def test_valid_workflow_passes(self):
        wf = _make_workflow()
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        validator = WorkflowValidator()
        result = validator.validate(wf, schema)
        assert result.valid

    def test_missing_dependency_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="n1",
                    name="N1",
                    type=NodeType.AGENT,
                    declared_inputs=[
                        DeclaredField(
                            name="x",
                            field_type=FieldType.STRING,
                            source_node_id="ghost",
                            source_field="y",
                        ),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        # State compiler itself will raise, but let's test the validator
        # on a valid compiled schema with a bad dependency
        wf2 = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="producer",
                    name="Producer",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="y", field_type=FieldType.STRING),
                    ],
                ),
                NodeDefinition(
                    id="consumer",
                    name="Consumer",
                    type=NodeType.AGENT,
                    declared_inputs=[
                        DeclaredField(
                            name="x",
                            field_type=FieldType.STRING,
                            source_node_id="nonexistent",
                            source_field="z",
                        ),
                    ],
                ),
            ],
        )
        schema2 = compiler.compile(
            _make_workflow(
                nodes=[
                    NodeDefinition(
                        id="producer",
                        name="Producer",
                        type=NodeType.AGENT,
                        declared_outputs=[
                            DeclaredField(name="y", field_type=FieldType.STRING),
                        ],
                    ),
                    NodeDefinition(id="consumer", name="Consumer", type=NodeType.AGENT),
                ],
            )
        )
        validator = WorkflowValidator()
        result = validator.validate(wf2, schema2)
        assert not result.valid
        codes = [e.code for e in result.errors]
        assert "MISSING_DEPENDENCY" in codes

    def test_illegal_routing_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="worker",
                    name="Worker",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="text", field_type=FieldType.STRING),
                    ],
                ),
                NodeDefinition(
                    id="gate",
                    name="Gate",
                    type=NodeType.DECISION,
                    config=NodeConfig(
                        decision_field="text",
                        true_target="a",
                        false_target="b",
                    ),
                ),
                NodeDefinition(id="a", name="A", type=NodeType.TOOL),
                NodeDefinition(id="b", name="B", type=NodeType.TOOL),
            ],
            edges=[
                EdgeDefinition(source_id="worker", target_id="gate"),
                EdgeDefinition(source_id="gate", target_id="a"),
                EdgeDefinition(source_id="gate", target_id="b"),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        validator = WorkflowValidator()
        result = validator.validate(wf, schema)
        assert not result.valid
        codes = [e.code for e in result.errors]
        assert "ILLEGAL_ROUTING" in codes

    def test_decision_node_without_field_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="gate",
                    name="Gate",
                    type=NodeType.DECISION,
                    config=NodeConfig(),  # No decision_field
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        validator = WorkflowValidator()
        result = validator.validate(wf, schema)
        assert not result.valid
        codes = [e.code for e in result.errors]
        assert "DECISION_NO_FIELD" in codes

    def test_decision_node_without_default_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="checker",
                    name="Checker",
                    type=NodeType.AGENT,
                    declared_outputs=[
                        DeclaredField(name="is_ok", field_type=FieldType.BOOLEAN),
                    ],
                ),
                NodeDefinition(
                    id="gate",
                    name="Gate",
                    type=NodeType.DECISION,
                    config=NodeConfig(
                        decision_field="is_ok",
                        true_target="a",
                        # No false_target, no default_target
                    ),
                ),
                NodeDefinition(id="a", name="A", type=NodeType.TOOL),
            ],
            edges=[
                EdgeDefinition(source_id="checker", target_id="gate"),
                EdgeDefinition(source_id="gate", target_id="a"),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        validator = WorkflowValidator()
        result = validator.validate(wf, schema)
        assert not result.valid
        codes = [e.code for e in result.errors]
        assert "DECISION_NO_DEFAULT" in codes

    def test_human_node_without_timeout_warns(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="reviewer",
                    name="Reviewer",
                    type=NodeType.HUMAN,
                    declared_outputs=[
                        DeclaredField(name="approved", field_type=FieldType.BOOLEAN),
                    ],
                    config=NodeConfig(),  # No timeout
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        validator = WorkflowValidator()
        result = validator.validate(wf, schema)
        warning_codes = [w.code for w in result.warnings]
        assert "HUMAN_NO_TIMEOUT" in warning_codes

    def test_tool_producing_decision_output_detected(self):
        wf = _make_workflow(
            nodes=[
                NodeDefinition(
                    id="tool1",
                    name="Tool",
                    type=NodeType.TOOL,
                    declared_outputs=[
                        DeclaredField(
                            name="is_eligible",
                            field_type=FieldType.BOOLEAN,
                        ),
                    ],
                ),
            ],
        )
        compiler = StateCompiler()
        schema = compiler.compile(wf)
        validator = WorkflowValidator()
        result = validator.validate(wf, schema)
        assert not result.valid
        codes = [e.code for e in result.errors]
        assert "TOOL_DECISION_OUTPUT" in codes

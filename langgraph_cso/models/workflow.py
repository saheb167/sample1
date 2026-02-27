"""
Workflow Definition Layer — Canvas Model.

Defines the JSON-serializable schema for user-designed workflows.
Users build workflows visually; this is the structured representation
of the canvas output.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class NodeType(str, Enum):
    """Allowed node types in a workflow canvas."""

    AGENT = "agent"
    TOOL = "tool"
    DECISION = "decision"
    HUMAN = "human"


class FieldType(str, Enum):
    """Explicit types for declared fields — no free-form strings."""

    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    OBJECT = "object"
    ARRAY = "array"


class DeclaredField(BaseModel):
    """A single declared input or output field on a node."""

    name: str = Field(..., min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_]*$")
    field_type: FieldType
    description: str = ""
    required: bool = True
    # For inputs: which upstream node.output this maps to
    source_node_id: str | None = None
    source_field: str | None = None

    @model_validator(mode="after")
    def validate_source_pair(self) -> DeclaredField:
        has_node = self.source_node_id is not None
        has_field = self.source_field is not None
        if has_node != has_field:
            raise ValueError(
                "source_node_id and source_field must both be set or both be None"
            )
        return self


class NodeConstraint(BaseModel):
    """
    Structural constraint attached to a node.
    Enforced at compile time — not a prompt hint.
    """

    constraint_type: str = Field(
        ...,
        description="Type of constraint: 'requires_decision', 'max_value', 'mandatory', 'sla_seconds'",
    )
    field: str | None = None
    value: Any = None
    message: str = ""


class NodeConfig(BaseModel):
    """Node-type-specific configuration."""

    # Agent nodes
    agent_model: str | None = None
    agent_system_prompt: str | None = None
    agent_temperature: float | None = Field(None, ge=0.0, le=2.0)

    # Tool nodes
    tool_name: str | None = None
    tool_version: str | None = None

    # Decision nodes
    decision_field: str | None = None
    true_target: str | None = None
    false_target: str | None = None
    default_target: str | None = None

    # Human nodes
    human_prompt_template: str | None = None
    human_timeout_seconds: int | None = Field(None, ge=0)


class EdgeDefinition(BaseModel):
    """A directed edge between two nodes."""

    source_id: str
    target_id: str
    condition: str | None = Field(
        None,
        description="Optional condition label (only for decision node outputs)",
    )


class NodeDefinition(BaseModel):
    """
    A single node in the workflow canvas.

    Inputs must reference upstream outputs via source_node_id/source_field.
    Outputs are explicitly typed and classified by the compiler.
    """

    id: str = Field(..., min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_\-]*$")
    name: str = Field(..., min_length=1, max_length=256)
    type: NodeType
    declared_inputs: list[DeclaredField] = Field(default_factory=list)
    declared_outputs: list[DeclaredField] = Field(default_factory=list)
    constraints: list[NodeConstraint] = Field(default_factory=list)
    config: NodeConfig = Field(default_factory=NodeConfig)

    @field_validator("declared_outputs")
    @classmethod
    def outputs_must_have_unique_names(
        cls, v: list[DeclaredField],
    ) -> list[DeclaredField]:
        names = [f.name for f in v]
        if len(names) != len(set(names)):
            raise ValueError("Output field names must be unique within a node")
        return v

    @field_validator("declared_inputs")
    @classmethod
    def inputs_must_have_unique_names(
        cls, v: list[DeclaredField],
    ) -> list[DeclaredField]:
        names = [f.name for f in v]
        if len(names) != len(set(names)):
            raise ValueError("Input field names must be unique within a node")
        return v


RESERVED_OUTPUT_NAMES = frozenset({
    "state", "graph", "config", "meta", "namespace",
    "execution_id", "tenant_id", "workflow_id",
})


class WorkflowDefinition(BaseModel):
    """
    Complete workflow definition as produced by the canvas UI.

    This is the top-level schema that gets validated, compiled,
    and wired into a LangGraph StateGraph.
    """

    workflow_id: str = Field(..., min_length=1, max_length=128)
    workflow_name: str = Field(..., min_length=1, max_length=256)
    version: str = Field(default="1.0.0")
    tenant_id: str = Field(..., min_length=1, max_length=128)
    nodes: list[NodeDefinition] = Field(..., min_length=1)
    edges: list[EdgeDefinition] = Field(default_factory=list)
    sop_version: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("nodes")
    @classmethod
    def node_ids_unique(cls, v: list[NodeDefinition]) -> list[NodeDefinition]:
        ids = [n.id for n in v]
        if len(ids) != len(set(ids)):
            raise ValueError("All node IDs must be unique")
        return v

    @model_validator(mode="after")
    def edges_reference_valid_nodes(self) -> WorkflowDefinition:
        node_ids = {n.id for n in self.nodes}
        for edge in self.edges:
            if edge.source_id not in node_ids:
                raise ValueError(
                    f"Edge source '{edge.source_id}' does not reference a valid node"
                )
            if edge.target_id not in node_ids:
                raise ValueError(
                    f"Edge target '{edge.target_id}' does not reference a valid node"
                )
        return self

    @model_validator(mode="after")
    def validate_no_reserved_output_names(self) -> WorkflowDefinition:
        for node in self.nodes:
            for output in node.declared_outputs:
                if output.name in RESERVED_OUTPUT_NAMES:
                    raise ValueError(
                        f"Node '{node.id}' uses reserved output name '{output.name}'"
                    )
        return self

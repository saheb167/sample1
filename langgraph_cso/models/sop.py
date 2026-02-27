"""
SOP (Standard Operating Procedure) models.

SOPs are parsed into structural constraints that are enforced
at compile time and runtime — not as prompt hints.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SOPRuleType(str, Enum):
    """Categories of SOP rules."""

    MANDATORY_STEP = "mandatory_step"
    REQUIRED_DECISION = "required_decision"
    ESCALATION_THRESHOLD = "escalation_threshold"
    PROHIBITED_ACTION = "prohibited_action"
    SLA_CONSTRAINT = "sla_constraint"
    NOTIFICATION_REQUIRED = "notification_required"


class SOPRule(BaseModel):
    """A single parsed SOP rule with structural enforcement semantics."""

    rule_id: str
    rule_type: SOPRuleType
    description: str
    # Structural enforcement fields
    field_name: str | None = None
    threshold_value: Any = None
    required_node_type: str | None = None
    required_node_name: str | None = None
    condition: str | None = None
    action: str | None = None
    severity: str = "error"  # "error" blocks, "warning" logs


class MandatoryNode(BaseModel):
    """A node that MUST exist in the workflow — enforced at compile time."""

    node_name: str
    node_type: str
    description: str
    sop_rule_id: str
    # If set, this node must appear after the specified node
    must_follow: str | None = None


class LockedEdge(BaseModel):
    """An edge that cannot be removed from the workflow."""

    source_node_name: str
    target_node_name: str
    description: str
    sop_rule_id: str


class StateInvariant(BaseModel):
    """
    A state invariant that must hold at all times.
    Checked after every node execution.
    """

    invariant_id: str
    description: str
    sop_rule_id: str
    # The namespace and field to check
    namespace: str
    field: str
    # Invariant type
    invariant_type: str  # "must_exist_before", "threshold_requires", "must_be_set"
    # Parameters
    condition_field: str | None = None
    condition_namespace: str | None = None
    threshold: Any = None
    required_value: Any = None


class RuntimeValidator(BaseModel):
    """
    A runtime check that runs before or after specific nodes.
    Unlike invariants (which are global), these are node-scoped.
    """

    validator_id: str
    description: str
    sop_rule_id: str
    target_node_id: str | None = None
    target_node_name: str | None = None
    phase: str = "pre"  # "pre" or "post"
    check_type: str  # "field_exists", "threshold_check", "approval_required"
    namespace: str | None = None
    field: str | None = None
    threshold: Any = None
    approval_field: str | None = None


class SOPManifest(BaseModel):
    """
    Complete parsed SOP — the output of the SOP ingestion engine.
    This is used by the compiler to enforce structural constraints.
    """

    sop_id: str
    sop_version: str
    sop_name: str
    source_text: str = ""
    rules: list[SOPRule] = Field(default_factory=list)
    mandatory_nodes: list[MandatoryNode] = Field(default_factory=list)
    locked_edges: list[LockedEdge] = Field(default_factory=list)
    state_invariants: list[StateInvariant] = Field(default_factory=list)
    runtime_validators: list[RuntimeValidator] = Field(default_factory=list)

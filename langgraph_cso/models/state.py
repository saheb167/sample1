"""
State models — the typed, namespaced state that the compiler derives.

Users never define state explicitly. The compiler infers it from the
workflow definition and produces a CompiledStateSchema.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class StateNamespace(str, Enum):
    """
    State is partitioned into strict namespaces.
    Each field belongs to exactly one namespace.
    Cross-namespace writes are forbidden.
    """

    INPUT = "input"
    CONTEXT = "context"
    WORKING = "working"
    DECISIONS = "decisions"
    OUTPUTS = "outputs"
    META = "meta"


class StateFieldDescriptor(BaseModel):
    """Describes a single field in the compiled state schema."""

    name: str
    namespace: StateNamespace
    field_type: str  # Python type string: "str", "int", "float", "bool", "dict", "list"
    source_node_id: str | None = None
    write_once: bool = False
    description: str = ""


class CompiledStateSchema(BaseModel):
    """
    The full state schema derived by the compiler.
    This is NOT user-authored — it is produced deterministically
    from the workflow definition.
    """

    workflow_id: str
    workflow_version: str
    fields: list[StateFieldDescriptor]
    field_index: dict[str, StateFieldDescriptor] = Field(default_factory=dict)

    def model_post_init(self, _context: Any) -> None:
        self.field_index = {f"{f.namespace.value}.{f.name}": f for f in self.fields}

    def get_field(self, namespace: StateNamespace, name: str) -> StateFieldDescriptor | None:
        return self.field_index.get(f"{namespace.value}.{name}")

    def get_namespace_fields(self, namespace: StateNamespace) -> list[StateFieldDescriptor]:
        return [f for f in self.fields if f.namespace == namespace]

    def get_decision_fields(self) -> list[StateFieldDescriptor]:
        return self.get_namespace_fields(StateNamespace.DECISIONS)

    def get_write_once_fields(self) -> list[str]:
        return [f"{f.namespace.value}.{f.name}" for f in self.fields if f.write_once]


# Maps FieldType enum to Python type strings
FIELD_TYPE_MAP = {
    "string": "str",
    "integer": "int",
    "float": "float",
    "boolean": "bool",
    "object": "dict",
    "array": "list",
}


class ExecutionState(BaseModel):
    """
    Runtime execution state instance — a concrete instantiation
    of the CompiledStateSchema with actual values.
    """

    execution_id: str
    workflow_id: str
    tenant_id: str
    graph_version: str

    input: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    working: dict[str, Any] = Field(default_factory=dict)
    decisions: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)

    # Track which fields have been written (for write-once enforcement)
    _written_fields: set[str] = set()

    class Config:
        arbitrary_types_allowed = True

    def model_post_init(self, _context: Any) -> None:
        object.__setattr__(self, "_written_fields", set())

    def get_namespace_dict(self, namespace: StateNamespace) -> dict[str, Any]:
        return getattr(self, namespace.value)

    def read_field(self, namespace: StateNamespace, name: str) -> Any:
        ns_dict = self.get_namespace_dict(namespace)
        return ns_dict.get(name)

    def write_field(
        self,
        namespace: StateNamespace,
        name: str,
        value: Any,
        *,
        write_once: bool = False,
    ) -> None:
        key = f"{namespace.value}.{name}"
        if write_once and key in self._written_fields:
            raise WriteOnceViolation(
                f"Field '{key}' is write-once and has already been written"
            )
        ns_dict = self.get_namespace_dict(namespace)
        ns_dict[name] = value
        self._written_fields.add(key)

    def snapshot(self) -> dict[str, Any]:
        """Produce an immutable snapshot of the current state for audit."""
        return {
            "execution_id": self.execution_id,
            "workflow_id": self.workflow_id,
            "tenant_id": self.tenant_id,
            "graph_version": self.graph_version,
            "input": dict(self.input),
            "context": dict(self.context),
            "working": dict(self.working),
            "decisions": dict(self.decisions),
            "outputs": dict(self.outputs),
            "meta": dict(self.meta),
        }


class WriteOnceViolation(Exception):
    """Raised when a write-once field is written to more than once."""

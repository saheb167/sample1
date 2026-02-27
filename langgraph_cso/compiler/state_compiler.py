"""
State Compiler — the core of the system.

Reads a WorkflowDefinition and deterministically produces a
CompiledStateSchema with properly namespaced, typed fields.

Users never define state. This compiler infers it.
"""

from __future__ import annotations

from langgraph_cso.models.workflow import (
    WorkflowDefinition,
    NodeDefinition,
    NodeType,
    DeclaredField,
    FieldType,
)
from langgraph_cso.models.state import (
    StateNamespace,
    StateFieldDescriptor,
    CompiledStateSchema,
    FIELD_TYPE_MAP,
)
from langgraph_cso.models.sop import SOPManifest
from langgraph_cso.compiler.errors import (
    MissingDependencyError,
    MultipleWriterError,
    NamespaceCollisionError,
)


# Output names that indicate a decision (written to decisions namespace)
DECISION_INDICATORS = frozenset({
    "approved", "rejected", "escalate", "is_eligible",
    "requires_review", "is_valid", "should_proceed",
    "needs_escalation", "is_refundable",
})


class StateCompiler:
    """
    Compiles a WorkflowDefinition into a CompiledStateSchema.

    Classification rules:
    - Agent outputs with boolean type or decision-indicator names → decisions
    - Agent outputs otherwise → working
    - Tool outputs → context
    - Decision node outputs → decisions (always)
    - Human node outputs → decisions (human decisions are authoritative)
    - All node inputs from external sources → input namespace
    """

    def __init__(self, sop_manifest: SOPManifest | None = None) -> None:
        self.sop_manifest = sop_manifest

    def compile(self, workflow: WorkflowDefinition) -> CompiledStateSchema:
        """
        Compile a workflow definition into a typed state schema.

        Raises CompilationError subclasses on any structural problem.
        """
        fields: list[StateFieldDescriptor] = []
        decision_writers: dict[str, list[str]] = {}  # field_name → [node_ids]

        # 1. Add meta fields (always present)
        fields.extend(self._meta_fields(workflow))

        # 2. Identify external inputs (inputs with no source)
        fields.extend(self._compile_external_inputs(workflow))

        # 3. Compile each node's outputs
        for node in workflow.nodes:
            node_fields = self._compile_node_outputs(node)
            for f in node_fields:
                # Track decision writers for multi-writer detection
                if f.namespace == StateNamespace.DECISIONS:
                    decision_writers.setdefault(f.name, []).append(
                        f.source_node_id or "unknown"
                    )
                fields.append(f)

        # 4. Validate input dependencies
        self._validate_input_dependencies(workflow, fields)

        # 5. Check for multiple decision writers
        self._check_multiple_decision_writers(decision_writers)

        # 6. Check for namespace collisions
        self._check_namespace_collisions(fields)

        # 7. Add SOP-required fields
        if self.sop_manifest:
            fields.extend(self._sop_required_fields())

        return CompiledStateSchema(
            workflow_id=workflow.workflow_id,
            workflow_version=workflow.version,
            fields=fields,
        )

    def _meta_fields(self, workflow: WorkflowDefinition) -> list[StateFieldDescriptor]:
        return [
            StateFieldDescriptor(
                name="execution_id",
                namespace=StateNamespace.META,
                field_type="str",
                description="Unique execution identifier",
            ),
            StateFieldDescriptor(
                name="workflow_version",
                namespace=StateNamespace.META,
                field_type="str",
                description="Workflow version at execution time",
            ),
            StateFieldDescriptor(
                name="current_node",
                namespace=StateNamespace.META,
                field_type="str",
                description="Currently executing node ID",
            ),
            StateFieldDescriptor(
                name="sop_version",
                namespace=StateNamespace.META,
                field_type="str",
                description="SOP version enforced during this execution",
            ),
        ]

    def _compile_external_inputs(
        self, workflow: WorkflowDefinition,
    ) -> list[StateFieldDescriptor]:
        """Inputs with no source_node_id are external workflow inputs."""
        fields: list[StateFieldDescriptor] = []
        seen: set[str] = set()
        for node in workflow.nodes:
            for inp in node.declared_inputs:
                if inp.source_node_id is None and inp.name not in seen:
                    fields.append(
                        StateFieldDescriptor(
                            name=inp.name,
                            namespace=StateNamespace.INPUT,
                            field_type=FIELD_TYPE_MAP[inp.field_type.value],
                            description=inp.description,
                        )
                    )
                    seen.add(inp.name)
        return fields

    def _compile_node_outputs(
        self, node: NodeDefinition,
    ) -> list[StateFieldDescriptor]:
        """Classify a node's outputs into the correct namespace."""
        fields: list[StateFieldDescriptor] = []
        for output in node.declared_outputs:
            namespace = self._classify_output(node, output)
            write_once = namespace == StateNamespace.DECISIONS
            fields.append(
                StateFieldDescriptor(
                    name=output.name,
                    namespace=namespace,
                    field_type=FIELD_TYPE_MAP[output.field_type.value],
                    source_node_id=node.id,
                    write_once=write_once,
                    description=output.description,
                )
            )
        return fields

    def _classify_output(
        self, node: NodeDefinition, output: DeclaredField,
    ) -> StateNamespace:
        """
        Determine which namespace an output field belongs to.

        Classification rules are deterministic and based on node type
        and field characteristics — never on LLM output.
        """
        if node.type == NodeType.DECISION:
            return StateNamespace.DECISIONS

        if node.type == NodeType.HUMAN:
            return StateNamespace.DECISIONS

        if node.type == NodeType.TOOL:
            return StateNamespace.CONTEXT

        # Agent node: classify based on field characteristics
        if node.type == NodeType.AGENT:
            if output.field_type == FieldType.BOOLEAN:
                return StateNamespace.DECISIONS
            if output.name in DECISION_INDICATORS:
                return StateNamespace.DECISIONS
            return StateNamespace.WORKING

        return StateNamespace.WORKING

    def _validate_input_dependencies(
        self,
        workflow: WorkflowDefinition,
        compiled_fields: list[StateFieldDescriptor],
    ) -> None:
        """Every input with a source must reference a real upstream output."""
        # Build a map of available outputs: node_id.field_name
        available: set[str] = set()
        for f in compiled_fields:
            if f.source_node_id:
                available.add(f"{f.source_node_id}.{f.name}")
        # Also consider external inputs
        for f in compiled_fields:
            if f.namespace == StateNamespace.INPUT:
                available.add(f"__input__.{f.name}")

        for node in workflow.nodes:
            for inp in node.declared_inputs:
                if inp.source_node_id is not None:
                    key = f"{inp.source_node_id}.{inp.source_field}"
                    if key not in available:
                        raise MissingDependencyError(
                            f"Node '{node.id}' input '{inp.name}' references "
                            f"'{inp.source_node_id}.{inp.source_field}' which "
                            f"does not exist as an upstream output",
                            node_id=node.id,
                        )

    def _check_multiple_decision_writers(
        self, decision_writers: dict[str, list[str]],
    ) -> None:
        """Decision fields must have exactly one writer."""
        for field_name, writers in decision_writers.items():
            if len(writers) > 1:
                raise MultipleWriterError(
                    f"Decision field '{field_name}' is written by multiple nodes: "
                    f"{writers}. Decision fields must have a single authoritative writer.",
                )

    def _check_namespace_collisions(
        self, fields: list[StateFieldDescriptor],
    ) -> None:
        """Detect same name used in multiple namespaces unsafely."""
        name_to_namespaces: dict[str, set[str]] = {}
        for f in fields:
            name_to_namespaces.setdefault(f.name, set()).add(f.namespace.value)

        for name, namespaces in name_to_namespaces.items():
            # A field can exist in 'meta' plus one other — meta is system-level.
            non_meta = namespaces - {"meta"}
            if len(non_meta) > 1:
                raise NamespaceCollisionError(
                    f"Field '{name}' appears in multiple non-meta namespaces: "
                    f"{non_meta}. This creates ambiguity and is forbidden."
                )

    def _sop_required_fields(self) -> list[StateFieldDescriptor]:
        """Add fields required by the SOP manifest."""
        fields: list[StateFieldDescriptor] = []
        if not self.sop_manifest:
            return fields

        for invariant in self.sop_manifest.state_invariants:
            fields.append(
                StateFieldDescriptor(
                    name=f"sop_check_{invariant.invariant_id}",
                    namespace=StateNamespace.META,
                    field_type="bool",
                    description=f"SOP invariant tracking: {invariant.description}",
                )
            )
        return fields

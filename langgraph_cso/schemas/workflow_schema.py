"""
JSON Schema for the WorkflowDefinition — used to validate canvas output
before it enters the compilation pipeline.

This schema is the contract between the UI layer and the backend.
"""

WORKFLOW_JSON_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "WorkflowDefinition",
    "description": "Schema for user-designed customer service workflows",
    "type": "object",
    "required": ["workflow_id", "workflow_name", "tenant_id", "nodes"],
    "properties": {
        "workflow_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 128,
            "description": "Unique workflow identifier",
        },
        "workflow_name": {
            "type": "string",
            "minLength": 1,
            "maxLength": 256,
            "description": "Human-readable workflow name",
        },
        "version": {
            "type": "string",
            "default": "1.0.0",
            "pattern": r"^\d+\.\d+\.\d+$",
            "description": "Semantic version of the workflow",
        },
        "tenant_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 128,
            "description": "Tenant identifier for multi-tenant isolation",
        },
        "sop_version": {
            "type": ["string", "null"],
            "description": "Version of the SOP this workflow was compiled against",
        },
        "metadata": {
            "type": "object",
            "description": "Arbitrary metadata",
        },
        "nodes": {
            "type": "array",
            "minItems": 1,
            "items": {"$ref": "#/$defs/NodeDefinition"},
            "description": "All nodes in the workflow",
        },
        "edges": {
            "type": "array",
            "items": {"$ref": "#/$defs/EdgeDefinition"},
            "description": "Directed edges connecting nodes",
        },
    },
    "$defs": {
        "FieldType": {
            "type": "string",
            "enum": ["string", "integer", "float", "boolean", "object", "array"],
        },
        "NodeType": {
            "type": "string",
            "enum": ["agent", "tool", "decision", "human"],
        },
        "DeclaredField": {
            "type": "object",
            "required": ["name", "field_type"],
            "properties": {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": r"^[a-z][a-z0-9_]*$",
                    "description": "Field name (snake_case)",
                },
                "field_type": {"$ref": "#/$defs/FieldType"},
                "description": {"type": "string", "default": ""},
                "required": {"type": "boolean", "default": True},
                "source_node_id": {
                    "type": ["string", "null"],
                    "description": "ID of the upstream node this input maps from",
                },
                "source_field": {
                    "type": ["string", "null"],
                    "description": "Name of the upstream output field",
                },
            },
        },
        "NodeConstraint": {
            "type": "object",
            "required": ["constraint_type"],
            "properties": {
                "constraint_type": {"type": "string"},
                "field": {"type": ["string", "null"]},
                "value": {},
                "message": {"type": "string", "default": ""},
            },
        },
        "NodeConfig": {
            "type": "object",
            "properties": {
                "agent_model": {"type": ["string", "null"]},
                "agent_system_prompt": {"type": ["string", "null"]},
                "agent_temperature": {
                    "type": ["number", "null"],
                    "minimum": 0.0,
                    "maximum": 2.0,
                },
                "tool_name": {"type": ["string", "null"]},
                "tool_version": {"type": ["string", "null"]},
                "decision_field": {"type": ["string", "null"]},
                "true_target": {"type": ["string", "null"]},
                "false_target": {"type": ["string", "null"]},
                "default_target": {"type": ["string", "null"]},
                "human_prompt_template": {"type": ["string", "null"]},
                "human_timeout_seconds": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                },
            },
        },
        "NodeDefinition": {
            "type": "object",
            "required": ["id", "name", "type"],
            "properties": {
                "id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": r"^[a-z][a-z0-9_\-]*$",
                },
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 256,
                },
                "type": {"$ref": "#/$defs/NodeType"},
                "declared_inputs": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/DeclaredField"},
                    "default": [],
                },
                "declared_outputs": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/DeclaredField"},
                    "default": [],
                },
                "constraints": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/NodeConstraint"},
                    "default": [],
                },
                "config": {
                    "$ref": "#/$defs/NodeConfig",
                    "default": {},
                },
            },
        },
        "EdgeDefinition": {
            "type": "object",
            "required": ["source_id", "target_id"],
            "properties": {
                "source_id": {"type": "string"},
                "target_id": {"type": "string"},
                "condition": {
                    "type": ["string", "null"],
                    "description": "Condition label (only for decision outputs)",
                },
            },
        },
    },
}

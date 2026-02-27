"""
Compilation errors — all must fail BEFORE deployment, not at runtime.
"""


class CompilationError(Exception):
    """Base class for all compilation errors."""

    def __init__(self, message: str, node_id: str | None = None) -> None:
        self.node_id = node_id
        super().__init__(message)


class MissingDependencyError(CompilationError):
    """An input references an upstream output that does not exist."""


class MultipleWriterError(CompilationError):
    """Multiple nodes write to the same decision field."""


class IllegalRoutingError(CompilationError):
    """A routing condition references a non-decision field."""


class SOPViolationError(CompilationError):
    """The workflow violates a mandatory SOP constraint."""


class NamespaceCollisionError(CompilationError):
    """A field name collides across namespaces in an unsafe way."""


class CycleDetectedError(CompilationError):
    """The workflow graph contains an illegal cycle."""


class InvalidDecisionError(CompilationError):
    """A decision node is misconfigured."""

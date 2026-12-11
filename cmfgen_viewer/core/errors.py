"""Errors shared across layers."""


class RunnerError(ValueError):
    """A refused or failed model operation, reported to the user as is."""


class ModelWorkflowError(ValueError):
    """Raised when an LTE/hydro workflow action is unavailable or unsafe."""

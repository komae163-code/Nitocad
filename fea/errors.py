"""
Typed failures for the FEA and topology-optimization pack.

A solve never turns an unavailable tool, a bad mesh or a non-converged run into a
success. Every failure carries a stable `code` and falls in one `category`, so the
API and the studio can show the real reason instead of a blank result.
"""
from __future__ import annotations

CATEGORIES = (
    "validation", "unavailableIntegration", "solver", "cancellation", "timeout",
)


class FEAInputError(ValueError):
    """The request is invalid (bad numbers, missing regions, not a STEP solid)."""

    code = "FEA_INPUT_INVALID"


class IntegrationUnavailable(RuntimeError):
    """gmsh or CalculiX is not installed or not runnable on this server."""

    code = "FEA_INTEGRATION_UNAVAILABLE"


class SolverFailure(RuntimeError):
    """Meshing, the solver run, or its result failed a check."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SolverTimeout(SolverFailure):
    """A bounded CalculiX run exceeded its time limit."""


class SolverCancelled(SolverFailure):
    """The person (or a shutdown) cancelled the run."""


def category_of(error: BaseException) -> str:
    if isinstance(error, FEAInputError):
        return "validation"
    if isinstance(error, IntegrationUnavailable):
        return "unavailableIntegration"
    if isinstance(error, SolverCancelled):
        return "cancellation"
    if isinstance(error, SolverTimeout):
        return "timeout"
    return "solver"


def code_of(error: BaseException) -> str:
    return getattr(error, "code", "FEA_FAILURE")

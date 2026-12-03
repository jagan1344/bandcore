"""Explicit error types raised by the pricing engine.

The engine never returns a silently degraded number: if a calculation cannot be
completed it raises one of these, and the API layer maps them to HTTP errors.
"""


class EngineError(Exception):
    """Base class for all pricing-engine errors."""

    code = "engine_error"


class InvalidBondError(EngineError):
    """The bond term sheet is internally inconsistent or unsupported."""

    code = "invalid_bond"


class InvalidSettlementError(EngineError):
    """The settlement date is outside the bond's life or otherwise invalid."""

    code = "invalid_settlement"


class ConvergenceError(EngineError):
    """A numerical solver failed to converge or no solution exists."""

    code = "no_convergence"


class CurveError(EngineError):
    """A yield curve is malformed or cannot be evaluated at the requested tenor."""

    code = "invalid_curve"

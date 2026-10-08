"""Stable, sanitized local identity failure contract."""


class LocalIdentityError(RuntimeError):
    """No trusted identity or session was produced."""

"""Shared type aliases of the data layer."""

from collections.abc import Callable

type Unsubscribe = Callable[[], None]
"""Returned by a callback registration; call it to remove the callback (idempotent)."""

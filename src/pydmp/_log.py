"""Package logger for pydmp, and the sensitive-call logging scope.

Importing this module attaches one ``logging.NullHandler`` to the ``pydmp`` logger, so a library user
who configures no logging sees no "no handlers could be found" output. Module loggers stay
``logging.getLogger(__name__)`` and propagate to it.

Inside :func:`sensitive_scope` (entered by every ``@sensitive`` call) the session logs a frame by its
direction, command root and length only. The scope is a context variable, so it follows the calling task;
the session reads it when a request is sent and keeps the answer for that request's reply.
"""

import contextlib
import logging
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Final

PACKAGE_LOGGER: Final[logging.Logger] = logging.getLogger("pydmp")
PACKAGE_LOGGER.addHandler(logging.NullHandler())

_SENSITIVE: Final[ContextVar[bool]] = ContextVar("pydmp_sensitive", default=False)


@contextlib.contextmanager
def sensitive_scope() -> Iterator[None]:
    """Mark the calling task's work as sensitive until the block exits (also on an exception).

    Yields:
        Nothing; scopes nest.
    """
    token = _SENSITIVE.set(True)
    try:
        yield
    finally:
        _SENSITIVE.reset(token)


def in_sensitive_scope() -> bool:
    """Return whether the calling task is inside :func:`sensitive_scope`.

    Returns:
        True inside the scope.
    """
    return _SENSITIVE.get()

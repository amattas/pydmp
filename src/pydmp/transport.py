"""``DMPTransport``: the 1.x name of :class:`pydmp.session.transport.Transport`.

An alias until the session rework replaces it; it leaves the public API later in 2.0.
"""

from .session.transport import Transport as DMPTransport

__all__ = ["DMPTransport"]

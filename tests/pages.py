"""Turn a reply body into the ``Data.payload`` the page parsers receive, through the real frame path."""

from pydmp.testing.frames import reply
from pydmp.wire.framing import FrameReader
from pydmp.wire.replies import Data, decode_reply


def page_payload(body: str, root: str) -> str:
    """Frame ``body`` as the panel sends it, split it with ``FrameReader`` and decode it.

    Args:
        body: The reply body, e.g. ``"*WBL001NFRONT\\x1e-"``.
        root: The data root the body must decode to.

    Returns:
        The decoded ``Data.payload``.
    """
    (frame,) = FrameReader().feed(reply("1", body))
    decoded = decode_reply(frame)
    assert isinstance(decoded, Data)
    assert decoded.root == root
    return decoded.payload

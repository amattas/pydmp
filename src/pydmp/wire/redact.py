"""The only log-redaction code in pydmp.

Every frame that reaches a log record passes through :func:`redact`. Each secret-carrying marker is
kept and the rest of its frame, up to CR, becomes ``<redacted>`` (docs/protocol.md):

- ``!V2`` — the remote key (Login ``!V2``).
- ``*P=`` — user codes, PINs and profiles (``?P=`` user codes).
- ``*U`` — profile rows (``?U`` profiles).
- ``!P=``, ``!U`` — user and profile write bodies, which mirror the read rows (User codes and profiles,
  "Writes (hazardous)").
- ``*ZZ``, ``*ZI``, ``*Zn`` — lockout code and network key material (Programming pages,
  "Sensitive — never log").

The marker must be inside the text given: callers redact whole frames, never raw socket chunks.
"""

import re
from typing import Final

REDACTED: Final = "<redacted>"
"""What replaces a secret frame tail."""

_SECRET_FRAME: Final = re.compile(r"(!V2|!P=|!U|\*P=|\*U|\*ZZ|\*ZI|\*Zn)[^\r]*")


def redact(text_or_bytes: str | bytes) -> str:
    """Return ``text_or_bytes`` as text with every secret-carrying frame tail replaced.

    Args:
        text_or_bytes: One or more frames, as text or raw bytes (decoded as UTF-8, undecodable
            bytes replaced).

    Returns:
        The text with each marker kept and the rest of its frame up to CR replaced by
        ``<redacted>``; text without a marker is returned unchanged.
    """
    text = text_or_bytes.decode("utf-8", errors="replace") if isinstance(text_or_bytes, bytes) else text_or_bytes
    return _SECRET_FRAME.sub(rf"\1{REDACTED}", text)

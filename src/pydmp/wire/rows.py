"""Write-row field types: the encoder-made ``!P=``/``!U`` row and the ``Row`` field that accepts only it.

Moved out of :mod:`pydmp.wire.fields` unchanged (docs/protocol.md "Writes").
"""

from dataclasses import InitVar, dataclass, field
from typing import Final, Literal, final

from .fields import RECORD_END, _printable, _reject

_ROW_TOKEN: Final = object()

type RowKind = Literal["user", "profile"]
"""A write row's kind: a ``!P=`` user row or a ``!U`` profile row."""


def _row_text(text: str) -> bool:
    """Whether ``text`` is printable ASCII ending in exactly one ``0x1E`` (a write row's only non-printable byte)."""
    return text.endswith(RECORD_END) and _printable(text[: -len(RECORD_END)])


@final
@dataclass(frozen=True, slots=True)
class EncodedRow:
    """One ``!P=`` or ``!U`` write row, made only by :mod:`pydmp.wire.encoders` (docs/protocol.md "Writes").

    Attributes:
        kind: ``"user"`` or ``"profile"``.
        text: The row as sent, its name ending in ``0x1E``; never shown in ``repr`` (it carries obfuscated codes).
    """

    kind: RowKind
    text: str = field(repr=False)
    # Init-only and never stored: dataclasses.replace() cannot carry it over, so a copy cannot swap the text.
    _token: InitVar[object]

    def __post_init__(self, _token: object) -> None:
        """Check the encoder token and the row's bytes.

        Raises:
            TypeError: If the row was not made by an encoder.
            DMPInvalidParameterError: If the text is not printable ASCII ending in one ``0x1E``.
        """
        if _token is not _ROW_TOKEN:
            raise TypeError("an EncodedRow is made only by pydmp.wire.encoders")
        if not _row_text(self.text):
            raise _reject(f"{self.kind} row", "must be printable ASCII ending in one 0x1E")


@final
@dataclass(frozen=True, slots=True)
class Row:
    """A write row of one kind (``!P=``, ``!U``), accepted only as an encoder-made :class:`EncodedRow`.

    There is no raw-string path: an :class:`EncodedRow` checks its bytes when it is made, and :meth:`render`
    checks them again, so ``build`` sends only validated bytes even from a row mutated past its frozen slots.
    ``name`` is the template placeholder, ``kind`` the row kind the field takes.
    """

    name: str
    kind: RowKind

    def render(self, value: object) -> str:
        """Return the row's text.

        Raises:
            DMPInvalidParameterError: If the value is not an :class:`EncodedRow` of ``kind`` whose text is
                printable ASCII ending in one ``0x1E``.
        """
        if not isinstance(value, EncodedRow) or value.kind != self.kind or not _row_text(value.text):
            raise _reject(self.name, f"must be an encoded {self.kind} row")
        return value.text

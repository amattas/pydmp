"""Command specs and the requests built from them.

A :class:`CommandSpec` describes one command pydmp may send; :meth:`CommandSpec.build` is the only way to
obtain a :class:`Request`, whose ``body`` is rendered by the spec's field validators.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Final, final

from .fields import Field

_BUILD_TOKEN: Final = object()


class Tier(Enum):
    """Safety tier of a command (normal API or opt-in hazardous)."""

    NORMAL = auto()
    HAZARDOUS = auto()


class CursorGroup(Enum):
    """Per-session cursor state a command shares with others (docs/protocol.md "Session")."""

    STATUS = auto()
    """``?WA``, ``?WB`` and ``?WX``."""
    HISTORY = auto()
    """``?EM`` and ``?EI``."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CommandSpec:
    """One command pydmp may send.

    Attributes:
        name: Stable identifier, e.g. ``"arm"``.
        template: Body template; each ``{placeholder}`` is one field's name.
        fields: The validators that render the placeholders, in template order.
        tier: Safety tier.
        cursor: Cursor state the command shares, if any.
        sensitive: Whether the request body or the reply rows carry secrets.
        timeout: Reply timeout override in seconds, if the command is slow.
    """

    name: str
    template: str
    fields: tuple[Field, ...] = ()
    tier: Tier = Tier.NORMAL
    cursor: CursorGroup | None = None
    sensitive: bool = False
    timeout: float | None = None

    def build(self, **values: object) -> "Request":
        """Validate ``values`` and build the request.

        Args:
            **values: One value per field, by field name.

        Returns:
            The request.
        """
        return Request(self, tuple(values.items()), _BUILD_TOKEN, self._render(values))

    def _render(self, values: Mapping[str, object]) -> str:
        return self.template.format_map(
            {f.name: f.render(values[f.name]) for f in self.fields}
        )


@final
@dataclass(frozen=True, slots=True)
class Request:
    """A validated request body, created only by :meth:`CommandSpec.build`.

    Attributes:
        spec: The spec it was built from.
        values: The raw values passed to ``build``.
        body: The rendered body (class, root and arguments), never shown in ``repr``.
    """

    spec: CommandSpec
    values: tuple[tuple[str, object], ...] = field(repr=False)
    _token: object = field(repr=False, compare=False)
    body: str = field(repr=False)

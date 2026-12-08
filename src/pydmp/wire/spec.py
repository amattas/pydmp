"""Command specs and the requests built from them.

A :class:`CommandSpec` describes one command pydmp may send; :meth:`CommandSpec.build` is the only way to
obtain a :class:`Request`, whose ``body`` is rendered by the spec's field validators.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Final, final

from ..exceptions import DMPInvalidParameterError
from .fields import Field
from .replies import Reply

__all__ = ["CommandSpec", "CursorGroup", "Request", "Tier"]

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
        expects: The reply kinds that answer the command (besides ``Nak`` and ``Rejected``, which may
            answer any command, except the faulted-zone arm refusals; a ``+V`` to a command that does
            not list ``SessionClosed`` ends the session with ``DMPSessionExpiredError``).
        reply_codes: The ``Ack`` codes or ``Data`` roots that answer it; another code or root is a
            reply to a different request (``+X`` answering ``!C`` is a desync). It also lists the
            command-specific ``Nak`` codes: the arm refusals ``-CS``/``-CL`` answer only a spec that
            lists them.
        check: Cross-field validator run on the rendered fields after each passed its own check; it
            raises ``DMPInvalidParameterError`` (``"<field>: <constraint>"``) for a combination the panel
            would accept but mis-apply.
        length: Exact body length of a fixed-width command, checked on every render, so no field can shift
            the fields after it or append text; ``None`` for a variable-width body.
    """

    name: str
    template: str
    fields: tuple[Field, ...] = ()
    tier: Tier = Tier.NORMAL
    cursor: CursorGroup | None = None
    sensitive: bool = False
    timeout: float | None = None
    expects: frozenset[type[Reply]] = frozenset()
    reply_codes: frozenset[str] = frozenset()
    check: Callable[[Mapping[str, str]], None] | None = None
    length: int | None = None

    def build(self, **values: object) -> "Request":
        """Validate ``values`` and build the request.

        Args:
            **values: One value per field, by field name.

        Returns:
            The request.

        Raises:
            DMPInvalidParameterError: If a field is missing, unknown or invalid
                (``"<spec>.<field>: <constraint>"``, never echoing the value).
        """
        snapshot = tuple((name, _freeze(value)) for name, value in values.items())
        return Request(self, snapshot, _BUILD_TOKEN)

    def __copy__(self) -> "CommandSpec":
        """Return ``self``: a spec is an immutable value and the registry checks it by identity."""
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> "CommandSpec":
        """Return ``self``: a spec is an immutable value and the registry checks it by identity."""
        del memo
        return self

    def __reduce__(self) -> tuple[Callable[[str], "CommandSpec"], tuple[str]]:
        """Pickle a registry spec by name, so it unpickles to the same object.

        Raises:
            TypeError: If the spec is not in the registry.
        """
        _registered_spec(self.name, self)
        return _registered_spec, (self.name,)

    def _render(self, values: Mapping[str, object]) -> str:
        names = [f.name for f in self.fields]
        if missing := [name for name in names if name not in values]:
            raise DMPInvalidParameterError(f"{self.name}: missing {', '.join(missing)}")
        if unknown := sorted(set(values) - set(names)):
            raise DMPInvalidParameterError(f"{self.name}: unknown {', '.join(unknown)}")
        try:
            rendered = {f.name: f.render(values[f.name]) for f in self.fields}
            if self.check is not None:
                self.check(rendered)
        except DMPInvalidParameterError as exc:
            raise DMPInvalidParameterError(f"{self.name}.{exc}") from exc
        body = self.template.format_map(rendered)
        if self.length is not None and len(body) != self.length:
            raise DMPInvalidParameterError(f"{self.name}: must render exactly {self.length} characters")
        return body


def _freeze(value: object) -> object:
    """Snapshot a non-string sequence as a tuple, so a request never shares a caller's mutable list."""
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return tuple(value)
    return value


def _registered_spec(name: str, expected: CommandSpec | None = None) -> CommandSpec:
    """Return the registry spec called ``name`` (and, if given, check it is ``expected``).

    Raises:
        TypeError: If there is no such registry spec.
    """
    from . import registry

    for spec in registry.ALL_SPECS:
        if spec.name == name and (expected is None or spec is expected):
            return spec
    raise TypeError(f"{name}: only registry commands can be pickled")


@final
@dataclass(frozen=True, slots=True)
class Request:
    """A validated request body, created only by :meth:`CommandSpec.build`.

    ``body`` is not an init field: it is always rendered from ``values`` through the spec's field
    validators, so ``dataclasses.replace`` cannot carry a forged body.

    Attributes:
        spec: The spec it was built from.
        values: The values passed to ``build``, with sequences snapshotted as tuples.
        body: The rendered body (class, root and arguments), never shown in ``repr``.
    """

    spec: CommandSpec
    values: tuple[tuple[str, object], ...] = field(repr=False)
    _token: object = field(repr=False, compare=False)
    body: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Check the build token, then render ``body``.

        Raises:
            TypeError: If the request was not created by :meth:`CommandSpec.build` (or a copy of one).
            DMPInvalidParameterError: If ``values`` do not satisfy the spec's fields.
        """
        if self._token is not _BUILD_TOKEN:
            raise TypeError("a Request is created only by CommandSpec.build")
        object.__setattr__(self, "body", self.spec._render(dict(self.values)))  # noqa: SLF001 - one unit with CommandSpec

"""Session rules of the fake panel: what a logged-in or logged-out session answers (docs/protocol.md).

Pure functions over a :class:`Connection` and the :class:`Scenario`; the socket, the account check and
scripted replies stay in :mod:`pydmp.testing.server`.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from ._pages import (
    EMPTY_WB,
    identity_reply,
    inventory_reply,
    profile_page,
    programming_page,
    record_page,
    user_page,
    version_reply,
    wa_page,
    wb_pages,
    wq_page,
)
from .frames import page
from .scenario import Scenario, fixed_digits

_CLOCK_READ: Final = "?EMS0000000001"
_DOOR_LAST: Final = 96
_DOOR_BAND: Final = range(17, _DOOR_LAST + 1)  # Door access !J<NN>: 17-96 answer +J on any panel

Violate = Callable[[str], None]

_LAST_PROFILE: Final = 100


@dataclass(eq=False)
class Connection:
    """Session state of one client connection (no socket).

    Attributes:
        logged_in: Whether the session is logged in.
        wb_pages: Pages left in the current ``?WB`` scan; ``None`` once ``*WB-`` was sent.
    """

    logged_in: bool = False
    wb_pages: deque[str] | None = None

    def reset(self) -> None:
        """Log out and forget the ``?WB`` cursor (``-VA``, ``-VC``, ``!V0``, idle expiry)."""
        self.logged_in = False
        self.wb_pages = None


def answer(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    """Reply bodies for one request body from the panel's own account.

    Args:
        scenario: Panel state.
        session: The requesting connection.
        body: Request after ``@AAAAA``, e.g. ``"!H"``.
        violate: Records a protocol violation.

    Returns:
        The reply bodies, in order.
    """
    if body[1:2] != "V" and not session.logged_in:
        # Framing/Session: before login every non-V frame gets +V, unless login is not required.
        if scenario.login_required:
            return ["+V"]
        session.logged_in = True
    handler = _HANDLERS.get(body[:3]) or _HANDLERS.get(body[:2])
    return handler(scenario, session, body, violate) if handler is not None else ["--"]


def _login(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del violate
    if not scenario.login_allowed:
        session.reset()
        return ["-VA"]
    if scenario.busy or (session.logged_in and scenario.login_required):
        return ["-VB"]
    if body[3:] != scenario.key:
        session.reset()
        return ["-VC"]
    session.logged_in = True
    account = scenario.account_digits
    return ["+V02" + account + account * len(scenario.areas)]


def _logout(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del scenario, body, violate
    session.reset()
    return ["+V"]


def _keep_alive(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del scenario, session, body, violate
    return ["*H"]


def _zones(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del violate
    if len(body) > len("?WB"):
        pages = wb_pages(scenario, body[3:])
        if pages is None:
            return ["--"]
        session.wb_pages = deque(pages)
    if not session.wb_pages:
        session.wb_pages = None
        return [EMPTY_WB]
    return [session.wb_pages.popleft()]


def _check_cursor(session: Connection, body: str, violate: Violate) -> None:
    if session.wb_pages is not None:
        # Framing/Session: ?WA, ?WB and ?WX share per-session cursor state.
        violate(f"{body[:3]} sent inside a ?WB scan (before its *WB-)")


def _areas(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    _check_cursor(session, body, violate)
    return [wa_page(scenario, body[3:]) or "--"]


def _inventory(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    _check_cursor(session, body, violate)
    return [inventory_reply(scenario) if body == "?WX" else "--"]


def _system_status(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [page("WS", (), scenario.system) if body == "?WS" else "--"]


def _outputs(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [wq_page(scenario, body[3:]) or "--"]


_FAVORITES: Final = 20
"""Favorites ``F01``-``F20`` (Outputs ``!Q``)."""


def _set_output(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    """``!Q<sss><m>``: ``+Q`` for a listed output or door, a favorite and ``!Q000O``, else ``-Q`` (Outputs ``!Q``).

    ``!Q000O`` and ``!QDnn`` answering ``+Q`` is docs/protocol.md open item 6 **[bench]**. The panel accepts
    any mode letter, so the fake does too; favorites ``F01``-``F20`` answer ``+Q`` and ``Gnn`` groups ``-Q``.
    The rule is stateless: a mode never changes what the next ``?WQ`` reads back.
    """
    del session, violate
    selector, mode = body[2:-1] if len(body) == len("!Q000O") else "", body[-1:]
    silence = selector == "000" and mode == "O"
    listed = selector in {output.selector for output in scenario.outputs}
    favorite = selector[:1] == "F" and selector[1:].isdigit() and 1 <= int(selector[1:]) <= _FAVORITES
    return ["+Q" if silence or listed or favorite else "-Q"]


def _door_access(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    """``!J<NN>``: ``+J`` for doors 01..device count and 17-96, else ``-JA`` (Door access; open item 6 **[bench]**).

    ``!J00`` is a violation: the panel writes outside its door table and still replies ``+J``.
    """
    del session
    door = fixed_digits(body[2:], 2)
    if door == 0:
        violate("!J00 sent (out-of-bounds door write)")
        return ["+J"]
    valid = door is not None and (1 <= door <= scenario.device_count or door in _DOOR_BAND)
    return ["+J" if valid else "-JA"]


def _keypad_message(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    """``!M<NN><LL><text>``: ``-MC`` for printer ``00``, else ``+M`` (any keypad; open item 6 **[bench]**)."""
    del scenario, session, violate
    return ["-MC" if body[2:4] == "00" else "+M"]


def _get_time(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    """``?EMS0000000001``: ``+EM`` + count ``00000`` + ``HHMMSS`` + ``MMDDYY`` + ``w`` + ``zz`` (Get time ``?EM``).

    Event windows (any other ``?EM`` argument) are not modelled: ``--``. The clock read is the ``!D`` + ``?EM``
    round trip's second half (open item 6 **[bench]**).
    """
    del session, violate
    clock = scenario.clock
    fields = clock.local_time.strftime("%H%M%S%m%d%y") + str(clock.weekday) + str(clock.offset_code).zfill(2)
    return ["+EM00000" + fields if body == _CLOCK_READ else "--"]


def _set_time(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    """``!D…``: always ``+D``, even for a malformed body, and the clock is not changed (open item 6 **[bench]**)."""
    del scenario, session, body, violate
    return ["+D"]


def _version(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [version_reply(scenario) if body == "? " else "--"]


def _identity(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [identity_reply(scenario) if body == "?ZX1" else "--"]


def _users(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [user_page(scenario, body[2:]) or "--"]


def _profiles(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session
    selector = fixed_digits(body[2:], 3)
    if selector is not None and selector > _LAST_PROFILE:
        violate(f"{body} above 100 (never send above 100)")
    return [profile_page(scenario, body[2:]) or "--"]


def _programming(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [programming_page(scenario, body[1:3], body[3:]) or "--"]


def _records(scenario: Scenario, session: Connection, body: str, violate: Violate) -> list[str]:
    del session, violate
    return [record_page(scenario, body[1:3], body[3:]) or "--"]


_HANDLERS: Final[dict[str, Callable[[Scenario, Connection, str, Violate], list[str]]]] = {
    "? ": _version,
    "?ZX": _identity,
    "!V2": _login,
    "!V0": _logout,
    "!H": _keep_alive,
    "?WB": _zones,
    "?WA": _areas,
    "?WX": _inventory,
    "?WS": _system_status,
    "?WQ": _outputs,
    "!Q": _set_output,
    "!J": _door_access,
    "!M": _keypad_message,
    "?EM": _get_time,
    "!D": _set_time,
    "?P=": _users,
    "?U": _profiles,
    **dict.fromkeys(("?ZL", "?Zl", "?Za", "?Zi", "?ZF", "?ZG"), _programming),
    **dict.fromkeys(("?ZK", "?ZH", "?ZQ"), _records),
}

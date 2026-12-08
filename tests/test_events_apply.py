"""``apply_event``: Serial 3 events to zone and area state, and the panel's attached listener.

Row ids carry the mapping's provenance. ``ref-``: the event means what the ``?WB``/``?WA`` letter means
(docs/protocol.md "Realtime events" and "Zones ``?WB``": ``X`` bypassed, ``L`` low battery, ``M`` missing;
``Zq`` ``OP`` disarmed, ``CL`` armed, ``LA`` late to arm). ``hass-``: hass-dmp's mapping, not a protocol
fact, unverified until a bench capture compares it with ``?WB`` **[bench]**. The reference's precedence holds
over both: ``X`` wins over every other letter, ``L`` only replaces ``N`` (and ``N`` does not clear it) and ``M``
only replaces ``O``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

import pytest

from pydmp import DMPStatusServer, ParsedEvent, parse_s3_message
from pydmp.entities import CommandSender, EntityRegistry
from pydmp.events.apply import apply_event
from pydmp.events.frame import message_from_body
from pydmp.testing import S3Client
from pydmp.testing.s3 import s3_body, s3_frame
from tests.fakes import ManualClock

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from pydmp import DMPPanel
    from pydmp.events.model import EventCallback
    from pydmp.model.types import Unsubscribe
    from pydmp.testing import FakePanel


def _event(event: str, *subs: str, minutes_ago: int = 0) -> ParsedEvent:
    return parse_s3_message(message_from_body("    1", s3_body(event, *subs), minutes_ago=minutes_ago))


def _zone(event: str, *subs: str, minutes_ago: int = 0) -> ParsedEvent:
    return _event(event, *subs, 'z 003"HALL', 'a 001"MAIN', minutes_ago=minutes_ago)


def _arming(code: str) -> ParsedEvent:
    return _event("Zq", f't "{code}', 'u 00001"ADMIN', 'a 001"MAIN')


# id, event, include_replays, letter before, returns, letter after, name after
APPLY_CASES: list[tuple[str, ParsedEvent, bool, str, bool, str, str]] = [
    ("ref-Zd-L", _zone("Zd"), False, "N", True, "L", "HALL"),
    ("ref-Zx-X", _zone("Zx", 't "BU'), False, "N", True, "X", "HALL"),
    ("ref-Zh-M", _zone("Zh"), False, "O", True, "M", "HALL"),
    # "Zones ?WB" precedence: X bypassed wins over every other letter, L only replaces N and M only replaces O.
    # A refused event changes nothing, its name included; a zone not held yet ("") is not guessed into L or M,
    # nor created. N is the reading L refines ("N normal (L low battery)"): an N event leaves L.
    ("ref-X-wins-over-Zc-DO", _zone("Zc", 't "DO'), False, "X", False, "X", "OLD"),
    ("ref-L-kept-on-Zc-DC", _zone("Zc", 't "DC'), False, "L", False, "L", "OLD"),
    ("ref-X-wins-over-Zr", _zone("Zr", 't "BU'), False, "X", False, "X", "OLD"),
    ("ref-Zd-on-open-keeps-O", _zone("Zd"), False, "O", False, "O", "OLD"),
    ("ref-Zh-on-normal-keeps-N", _zone("Zh"), False, "N", False, "N", "OLD"),
    ("ref-Zd-on-unheld-zone-not-created", _zone("Zd"), False, "", False, "", ""),
    ("hass-Zy-resets-X", _zone("Zy", 't "BU'), False, "X", True, "N", "HALL"),
    ("ref-Zq-CL-armed", _arming("CL"), False, "D", True, "A", "MAIN"),
    ("ref-Zq-OP-disarmed", _arming("OP"), False, "A", True, "D", "MAIN"),
    ("ref-Zq-LA-ignored", _arming("LA"), False, "D", False, "D", "OLD"),
    ("hass-Zt-S", _zone("Zt", 't "BU'), False, "N", True, "S", "HALL"),
    ("hass-Zw-S", _zone("Zw", 't "BU'), False, "N", True, "S", "HALL"),
    ("hass-Zr-N", _zone("Zr", 't "BU'), False, "O", True, "N", "HALL"),
    ("hass-Zy-N", _zone("Zy", 't "BU'), False, "O", True, "N", "HALL"),
    ("hass-Zc-DO-O", _zone("Zc", 't "DO'), False, "N", True, "O", "HALL"),
    ("hass-Zc-HO-O", _zone("Zc", 't "HO'), False, "N", True, "O", "HALL"),
    ("hass-Zc-FO-O", _zone("Zc", 't "FO'), False, "N", True, "O", "HALL"),
    ("hass-Zc-DC-N", _zone("Zc", 't "DC'), False, "O", True, "N", "HALL"),
    # An alarm is not a zone status letter; alarm tracking stays with the application.
    ("Za-ignored", _zone("Za", 't "BU'), False, "N", False, "N", "OLD"),
    # "Zf: walk-test fail", not a zone trouble (hass-dmp mapped it to S).
    ("Zf-ignored", _zone("Zf"), False, "N", False, "N", "OLD"),
    ("replay-ignored", _zone("Zx", 't "BU', minutes_ago=5), False, "N", False, "N", "OLD"),
    ("replay-included", _zone("Zx", 't "BU', minutes_ago=5), True, "N", True, "X", "HALL"),
    ("same-state-returns-false", _zone("Zx", 't "BU'), False, "X", False, "X", "HALL"),
    # Zone 000 (an out-of-range number) names no zone: nothing is created or changed.
    ("zone-000-ignored", _event("Zx", 't "BU', 'z 000"NONE'), False, "N", False, "N", "OLD"),
]


@pytest.mark.parametrize(
    ("event", "include_replays", "before", "returns", "after", "name"),
    [pytest.param(*case, id=case_id) for case_id, *case in APPLY_CASES],
)
def test_apply_event(
    event: ParsedEvent, *, include_replays: bool, before: str, returns: bool, after: str, name: str
) -> None:
    registry = EntityRegistry(cast("CommandSender", object()))
    is_area = event.category == "Zq"
    if before:
        (registry.area(1) if is_area else registry.zone(3)).update_state(before, "OLD")
    assert apply_event(registry, event, include_replays=include_replays) is returns
    entity = registry.areas.get(1) if is_area else registry.zones.get(3)
    held = None if entity is None else (entity.state or "", entity.name)
    assert held == ((after, name) if after else None)


ZX_BODY = s3_body("Zx", 't "BU', 'z 001"FRONT DOOR', 'a 001"PERIMETER')
ZU_BODY = s3_body("Zu", 't "CH', 'u 00002"BOB')
ZX_1, ZU = s3_frame(ZX_BODY), s3_frame(ZU_BODY)


def _user_scans(fake: FakePanel) -> int:
    return sum(frame[6:-1] == b"?P=0000" for frame in fake.requests)


async def _until(predicate: Callable[[], object]) -> None:
    async with asyncio.timeout(3):
        while not predicate():  # noqa: ASYNC110 - the fake panel answers on its own thread
            await asyncio.sleep(0.01)


async def _load_users(panel: DMPPanel, fake: FakePanel) -> None:
    """A consumer call that loads the user cache (one empty ``?P=`` page, "?P= user codes")."""
    fake.script("?P=0000", "*P=----")
    await panel.check_code("1234", refresh_if_missing=False)


async def _zx(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    panel.attach_status_server(server)
    await client.send(ZX_1)
    await _until(lambda: panel.zone(1).state == "X")
    assert panel.zone(1).name == "FRONT DOOR"
    # No consumer loaded the user cache: a Zu (forgeable, like any frame) sets off no ?P= scan.
    await client.send(ZU)
    await asyncio.sleep(0.2)
    assert _user_scans(fake) == 0


async def _zu(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    await _load_users(panel, fake)
    panel.attach_status_server(server)
    fake.script("?P=0000", "*P=----")
    await client.send(ZU)
    await _until(lambda: _user_scans(fake) == 2)


async def _detach(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    del fake
    panel.attach_status_server(server)
    panel.attach_status_server(server)  # idempotent: one subscription, so one detach ends delivery
    panel.detach_status_server(DMPStatusServer(port=0))  # never attached: a no-op
    panel.detach_status_server(server)
    await client.send(ZX_1)
    await asyncio.sleep(0.2)
    assert panel.zone(1).state is None


class _HeldSource:
    """A listener whose events are handed over by the test, so one can be queued before a detach."""

    def __init__(self) -> None:
        self.callbacks: list[EventCallback] = []

    def subscribe(self, callback: EventCallback) -> Unsubscribe:
        self.callbacks.append(callback)
        return lambda: None


async def _queued_then_detached(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    del server, client
    await _load_users(panel, fake)
    source = _HeldSource()
    panel.attach_status_server(source)
    # A thread-hosted listener's events reach the panel loop through call_soon_threadsafe: one queued before
    # the detach runs after it, and must change nothing nor start a ?P= refresh, even once the same listener
    # is attached again (the new subscription's token is not the queued delivery's).
    for body in (ZX_BODY, ZU_BODY):
        source.callbacks[0](parse_s3_message(message_from_body("    1", body)))
    panel.detach_status_server(source)
    panel.attach_status_server(source)
    await asyncio.sleep(0.2)
    assert (panel.zone(1).state, _user_scans(fake)) == (None, 1)


async def _foreign_account(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    await _load_users(panel, fake)
    panel.attach_status_server(server)
    # Frames are not authenticated: another panel's account on a shared listener changes nothing here.
    for body in (ZX_BODY, ZU_BODY):
        await client.send(s3_frame(body, account="    2"))
    await asyncio.sleep(0.2)
    assert (panel.zone(1).state, _user_scans(fake)) == (None, 1)


async def _zu_rate_limited(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    clock = ManualClock()
    panel._event_clock = clock
    await _load_users(panel, fake)
    panel.attach_status_server(server)
    fake.script("?P=0000", "*P=----")
    fake.script("?P=0000", "*P=----")
    await client.send(ZU)
    await _until(lambda: _user_scans(fake) == 2)
    # A second Zu inside the 60 s window: one trailing refresh once the window has passed.
    await client.send(ZU)
    await _until(lambda: _user_scans(fake) == 3)
    (wait,) = clock.sleeps
    assert 59 < wait <= 60


async def _zu_in_flight_detach(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
    await _load_users(panel, fake)
    panel.attach_status_server(server)
    fake.script("?P=0000")  # no reply: the refresh's ?P= request stays on the wire
    await client.send(ZU)
    await _until(lambda: _user_scans(fake) == 2)
    # Cancelling a request already sent closes the session, so detach leaves an in-flight refresh to finish.
    panel.detach_status_server(server)
    await asyncio.sleep(0.1)
    assert panel.is_connected


async def _events_while_disconnected(
    panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client
) -> None:
    del fake
    panel.attach_status_server(server)
    # Serial 3 is the panel's own connection: it keeps reporting while the command session is down.
    await panel.disconnect()
    await client.send(ZX_1)
    await _until(lambda: panel.zone(1).state == "X")


def _refresh_tasks() -> list[asyncio.Task[object]]:
    return [task for task in asyncio.all_tasks() if task.get_name() == "pydmp-user-refresh"]


def _zu_refresh_cancelled(end: str) -> Callable[[DMPPanel, FakePanel, DMPStatusServer, S3Client], Awaitable[None]]:
    """A trailing ``Zu`` refresh waiting for its window does not outlive the listener's detach or a disconnect."""

    async def scenario(panel: DMPPanel, fake: FakePanel, server: DMPStatusServer, client: S3Client) -> None:
        clock = ManualClock(gated=True)
        panel._event_clock = clock
        await _load_users(panel, fake)
        panel.attach_status_server(server)
        fake.script("?P=0000", "*P=----")
        await client.send(ZU)
        await _until(lambda: _user_scans(fake) == 2)
        await client.send(ZU)
        await _until(lambda: clock.sleeps)  # the trailing refresh waits for the window to end
        if end == "detach":
            panel.detach_status_server(server)
        else:
            await panel.disconnect()
        await _until(lambda: not _refresh_tasks())

    return scenario


@pytest.fixture
async def listener() -> AsyncIterator[DMPStatusServer]:
    server = DMPStatusServer("127.0.0.1", 0)
    await server.start()
    yield server
    await server.stop()


@pytest.mark.parametrize(
    "scenario",
    [
        pytest.param(_zx, id="Zx-and-Zu-without-loaded-cache"),
        pytest.param(_zu, id="Zu"),
        pytest.param(_detach, id="detach"),
        pytest.param(_queued_then_detached, id="event-queued-before-detach-ignored"),
        pytest.param(_foreign_account, id="foreign-account-ignored"),
        pytest.param(_zu_rate_limited, id="zu-rate-limited"),
        pytest.param(_zu_refresh_cancelled("detach"), id="zu-refresh-cancelled-on-detach"),
        pytest.param(_zu_refresh_cancelled("disconnect"), id="zu-refresh-cancelled-on-disconnect"),
        pytest.param(_zu_in_flight_detach, id="zu-refresh-in-flight-survives-detach"),
        pytest.param(_events_while_disconnected, id="events-applied-while-disconnected"),
    ],
)
async def test_attached_server_updates_panel(
    connected_panel: DMPPanel,
    fake_panel: FakePanel,
    listener: DMPStatusServer,
    scenario: Callable[[DMPPanel, FakePanel, DMPStatusServer, S3Client], Awaitable[None]],
) -> None:
    async with S3Client("127.0.0.1", listener.port) as client:
        await scenario(connected_panel, fake_panel, listener, client)

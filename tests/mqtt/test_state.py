"""State and event topics of the MQTT bridge over ``FakePanel``, ``FakeBroker`` and ``S3Client``.

Each row runs the bridge until the panel is ``online``, drives it, then checks one topic's exact bytes: the
retained payload, or for ``event`` the (never retained) publish.
"""

import asyncio
import dataclasses
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import pytest

from pydmp import Backoff, PanelSnapshot
from pydmp.events.frame import message_from_body
from pydmp.events.parser import parse_s3_message
from pydmp.mqtt import bridge as bridge_mod
from pydmp.mqtt.client import Will
from pydmp.mqtt.inbox import EVENT_QUEUE, RefreshOverlay
from pydmp.testing import FakeArea, FakeOutput, FakeZone, Scenario
from pydmp.testing.s3 import s3_body, s3_frame
from tests.mqtt.conftest import BASE, POLL, BridgeHarness, Harness
from tests.mqtt.fake_broker import Published

type Drive = Callable[[Harness], Awaitable[None]]


async def _idle(h: Harness) -> None:
    del h


async def _state_before_online(h: Harness) -> None:
    assert h.broker.settings[0].will == Will(f"{BASE}/availability", b"offline", 1, retain=True)
    topics = [message.topic for message in h.broker.publishes]
    online = h.broker.publishes.index(Published(f"{BASE}/availability", b"online", 1, retain=True))
    assert {f"{BASE}/identity", f"{BASE}/system", f"{BASE}/area/1", f"{BASE}/zone/3", f"{BASE}/output/D01"} <= set(
        topics[:online]
    )


async def _unchanged_poll_then_change(h: Harness) -> None:
    await h.next_poll(1)  # a second refresh with nothing changed
    await h.waiting(2)  # its interval started: that refresh has published everything it was going to
    before = len(h.broker.publishes)
    zones = (FakeZone(1, "FRONT DOOR", status="O"), *h.fake.scenario.zones[1:])
    h.fake.scenario = dataclasses.replace(h.fake.scenario, zones=zones)
    await h.next_poll(2)
    await h.broker.wait_for(f"{BASE}/zone/1", b'{"bypassed":false,"name":"FRONT DOOR","number":1,"state":"open"}')
    assert [message.topic for message in h.broker.publishes[before:]] == [f"{BASE}/zone/1"]


async def _shutdown(h: Harness) -> None:
    with pytest.raises(RuntimeError, match="once"):  # bounded: a second run would never end on its own
        await asyncio.wait_for(h.bridge.run(), 1.0)  # one run at a time: it would share the first one's queues
    await asyncio.wait_for(h.bridge.stop(), 5.0)  # bounded: a stop that never returns fails
    assert h.broker.publishes[-1].topic == f"{BASE}/availability"
    assert h.fake.requests[-1] == b"@    1!V0\r"
    with pytest.raises(RuntimeError, match="once"):
        await asyncio.wait_for(h.bridge.run(), 1.0)  # ...and none after it: its stop() would not wait for it


async def _mid_refresh(h: Harness) -> None:
    h.fake.delay("?WS", 0.3)
    status_queries = sum(request.startswith(b"@    1?WS") for request in h.fake.requests)
    await h.next_poll(1)
    await h.until(lambda: sum(request.startswith(b"@    1?WS") for request in h.fake.requests) > status_queries)


async def _shutdown_mid_refresh(h: Harness) -> None:
    await _mid_refresh(h)
    await _shutdown(h)  # a cancelled request would close the session (fail-closed) and lose the logout


async def _shutdown_mid_command(h: Harness) -> None:
    h.fake.delay("?EM", 0.3)
    assert h.broker.inject(f"{BASE}/command/set_clock", b'{"time":"2026-12-06T00:05:09"}')
    await h.until(lambda: any(request.startswith(b"@    1?EM") for request in h.fake.requests))
    await _shutdown(h)  # set_clock (?EM, then !D) ends before the logout: it may not take the lock between them
    assert list(h.fake.requests[-3:-1]) == [b"@    1?EMS0000000001\r", b"@    1!D120509120626105\r"]


async def _shutdown_hung_command(h: Harness) -> None:
    started = asyncio.Event()

    async def hang() -> None:
        started.set()
        await asyncio.Event().wait()  # a command that never returns, with no request on the wire
        raise AssertionError("unreachable")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bridge_mod, "PANEL_CALL_WAIT_SECONDS", 0.2)
        patch.setattr(h.bridge._panel, "sensor_reset", hang)
        assert h.broker.inject(f"{BASE}/command/sensor_reset", b"{}")
        await asyncio.wait_for(started.wait(), 2.0)
        async with asyncio.timeout(2.0):  # the same bound as a hung resync, then the hung command is cancelled
            await _shutdown(h)


_SET_CLOCK: Mapping[str, object] = {"enabled": True, "hazardous": ["set_clock"]}
_COMMANDS: Mapping[str, object] = {"enabled": True}


async def _cancelled_twice_mid_refresh(h: Harness) -> None:
    await _mid_refresh(h)
    h.run.cancel()
    await h.broker.wait_for(f"{BASE}/availability", b"offline", count=2)  # the shutdown now waits for the refresh
    h.run.cancel()  # e.g. a host's wait_for timeout: the shutdown still ends, logout included
    await asyncio.wait([h.run], timeout=2.0)
    assert h.run.cancelled()
    await asyncio.wait_for(h.bridge.stop(), 1.0)
    assert h.fake.requests[-1] == b"@    1!V0\r"


async def _shutdown_mid_resync(h: Harness) -> None:
    h.fake.drop()
    await h.broker.wait_for(f"{BASE}/availability", b"offline", count=2)  # the first went out at connect
    h.fake.delay("?WS", 0.3)  # ?WS ends a refresh: after a reconnect only the supervisor's resync sends it
    status_queries = sum(request.startswith(b"@    1?WS") for request in h.fake.requests)
    await h.until(lambda: Backoff().initial in h.clock.sleeps)
    h.clock.advance(Backoff().initial)
    await h.until(lambda: sum(request.startswith(b"@    1?WS") for request in h.fake.requests) > status_queries)
    await _shutdown(h)


async def _shutdown_hung_resync(h: Harness) -> None:
    started = asyncio.Event()

    async def hang() -> PanelSnapshot:
        started.set()
        await asyncio.Event().wait()  # a resync that never returns, with no request on the wire
        raise AssertionError("unreachable")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bridge_mod, "PANEL_CALL_WAIT_SECONDS", 0.2)
        h.fake.drop()
        await h.broker.wait_for(f"{BASE}/availability", b"offline", count=2)
        patch.setattr(h.bridge._panel, "refresh", hang)
        await h.until(lambda: Backoff().initial in h.clock.sleeps)
        h.clock.advance(Backoff().initial)
        await asyncio.wait_for(started.wait(), 2.0)
        async with asyncio.timeout(2.0):  # bounded by PANEL_CALL_WAIT_SECONDS, then the hung call is cancelled
            await _shutdown(h)


_ZX_FRONT = s3_body("Zx", 't "BU', 'z 001"FRONT DOOR', 'a 001"PERIMETER')
_ZQ_PERIMETER = s3_body("Zq", 't "CL', 'u 00001"ADMIN', 'a 001"PERIMETER')
_ZQ_PERIMETER_OPEN = s3_body("Zq", 't "OP', 'u 00001"ADMIN', 'a 001"PERIMETER')
_ZY_FRONT = s3_body("Zy", 't "BU', 'z 001"FRONT DOOR', 'a 001"PERIMETER')
_ZA_HALL = s3_body("Za", 't "BU', 'z 003"HALL MOTION', 'a 002"INTERIOR')
_ZA_HALL_EVENT = (
    b'{"area":2,"area_name":"INTERIOR","category":"Za","is_replay":false,"minutes_ago":0,"qualifiers":[],'
    b'"system_code":null,"type_code":"BU","user":null,"zone":3}'
)
_FRONT_NORMAL = b'{"bypassed":false,"name":"FRONT DOOR","number":1,"state":"normal"}'


def _applied_at_once(body: str, topic: str) -> Drive:
    async def drive(h: Harness) -> None:
        await h.send_s3(s3_frame(body))
        await h.broker.wait_for(f"{BASE}/{topic}", count=2)  # the poll's state, then the event's
        assert h.clock.sleeps.count(POLL) == 1  # still waiting for the first poll interval

    return drive


async def _bypass_during_poll(h: Harness) -> None:
    h.fake.delay("?WB", 0.5)
    zone_scans = sum(request.startswith(b"@    1?WB") for request in h.fake.requests)
    await h.next_poll(1)
    await h.until(lambda: sum(request.startswith(b"@    1?WB") for request in h.fake.requests) > zone_scans)
    await h.send_s3(s3_frame(_ZX_FRONT))  # applied while the poll still reads the older zone status
    await h.broker.wait_for(f"{BASE}/zone/1", count=2)  # the poll's normal at connect, then the event's bypassed
    await h.waiting(2)  # that poll has ended and published what it was going to


async def _restore_as_poll_ends(h: Harness) -> None:
    refresh = h.bridge._panel.refresh

    async def refresh_then_restore() -> PanelSnapshot:
        snapshot = await refresh()  # its older scan (zone 1 normal) is in the registry now
        # The Zx applied before this refresh ends, however slow its Serial 3 delivery was (not the ?WB delay).
        await h.broker.wait_for(f"{BASE}/zone/1", count=2)
        # Newer than the Zx; a reset (Zy), as only it takes a zone out of bypassed (?WB letter precedence).
        h.bridge._inbox.put(parse_s3_message(message_from_body("    1", _ZY_FRONT)))
        return snapshot

    h.bridge._panel.refresh = refresh_then_restore  # type: ignore[method-assign]
    await _bypass_during_poll(h)
    # The event task takes the Zy only after the poll has ended: wait for its publish, not for the next poll.
    await h.broker.wait_for(f"{BASE}/zone/1", count=3)  # normal at connect, the Zx's bypassed, the Zy's


async def _alarm_event(h: Harness) -> None:
    await h.send_s3(s3_frame(_ZA_HALL))
    await h.broker.wait_for(f"{BASE}/event")


async def _replayed_bypass(h: Harness) -> None:
    await h.send_s3(s3_frame(_ZX_FRONT, minutes_ago=5), s3_frame(_ZA_HALL))
    await h.broker.wait_for(f"{BASE}/event", _ZA_HALL_EVENT)  # the replay before it has been handled
    replay = json.loads(h.broker.payloads(f"{BASE}/event")[0])
    assert (replay["category"], replay["minutes_ago"], replay["is_replay"]) == ("Zx", 5, True)


async def _foreign_bypass(h: Harness) -> None:
    await h.send_s3(s3_frame(_ZX_FRONT, account="    2"), s3_frame(_ZA_HALL))
    await h.broker.wait_for(f"{BASE}/event", _ZA_HALL_EVENT)  # the foreign frame before it has been handled
    assert h.broker.payloads(f"{BASE}/event") == [_ZA_HALL_EVENT]


@dataclass(frozen=True)
class Row:
    """One row: the panel, what the test does once online, and the topic it checks."""

    scenario: Scenario
    topic: str
    payload: bytes
    drive: Drive = _idle
    listener: bool = False
    commands: Mapping[str, object] | None = None


_ROWS = [
    # "Version `? `", "Identity `?ZX1`": PanelIdentity.to_dict(), cached at connect.
    pytest.param(
        Row(
            Scenario(),
            "identity",
            b'{"build_date":"2021-12-17","firmware_level":213,"mac":"000b9402c5a9","model":"X150","serial":"00035FE1"}',
        ),
        id="identity",
    ),
    # Retained availability is also the last will; every state topic is published before "online".
    pytest.param(Row(Scenario(), "availability", b"online", _state_before_online), id="availability-online"),
    # "System status `?WS`": positions 3 5 6 8 9 11 13; `-` is an unused item, `R` reads normal.
    pytest.param(
        Row(
            Scenario(system="-----TN-RN----"),
            "system",
            b'{"ac_power":"trouble","battery":"normal","printer":"normal","tamper":"normal",'
            b'"telephone_line_1":null,"telephone_line_2":null,"wireless":null}',
        ),
        id="system",
    ),
    # "Areas `?WA<aa>`": status Y/B armed, flags f2 alarm, f3 schedule, f4 late.
    pytest.param(
        Row(
            Scenario(areas=(FakeArea(1, "PERIMETER", armed=True, burglary=True, alarm=True, late=True),), zones=()),
            "area/1",
            b'{"alarm":true,"late":true,"name":"PERIMETER","number":1,"schedule":false,"state":"armed"}',
        ),
        id="area-flags",
    ),
    # "Zones `?WB`": X (bypassed) wins over every other status; bypassed is read from it, never queried.
    pytest.param(
        Row(
            Scenario(zones=(FakeZone(2, "BACK DOOR", status="X"),)),
            "zone/2",
            b'{"bypassed":true,"name":"BACK DOOR","number":2,"state":"bypassed"}',
        ),
        id="zone-status-bypass",
    ),
    # "Outputs `?WQ<sss>`": letters O P S T W a t.
    pytest.param(
        Row(
            Scenario(outputs=(FakeOutput("001", "SIREN", "S"), FakeOutput("D01", "STRIKE", "a"))),
            "output/D01",
            b'{"name":"STRIKE","selector":"D01","state":"panic_alarm"}',
        ),
        id="output",
    ),
    # A poll whose refresh read nothing new publishes nothing; the next one publishes only the change.
    pytest.param(
        Row(
            Scenario(),
            "zone/1",
            b'{"bypassed":false,"name":"FRONT DOOR","number":1,"state":"open"}',
            _unchanged_poll_then_change,
        ),
        id="poll-unchanged-silent",
    ),
    # stop() publishes offline itself (a clean disconnect fires no last will), then logs out (!V0).
    pytest.param(Row(Scenario(), "availability", b"offline", _shutdown), id="shutdown-offline"),
    # ...also when stop() arrives while a poll waits for the panel's reply: the refresh ends before the logout.
    pytest.param(Row(Scenario(), "availability", b"offline", _shutdown_mid_refresh), id="shutdown-mid-refresh"),
    # ...and while an MQTT command waits for a reply: the whole command ends before the logout.
    pytest.param(
        Row(Scenario(), "availability", b"offline", _shutdown_mid_command, commands=_SET_CLOCK),
        id="shutdown-mid-command",
    ),
    # ...and when the shutdown itself is cancelled again while it waits for that refresh.
    pytest.param(
        Row(Scenario(), "availability", b"offline", _cancelled_twice_mid_refresh), id="shutdown-cancelled-twice"
    ),
    # ...and while the supervisor's resync after a reconnect waits for one.
    pytest.param(Row(Scenario(), "availability", b"offline", _shutdown_mid_resync), id="shutdown-mid-resync"),
    # ...and when that resync never returns: the shutdown cancels it after PANEL_CALL_WAIT_SECONDS, then logs out.
    pytest.param(Row(Scenario(), "availability", b"offline", _shutdown_hung_resync), id="shutdown-hung-resync"),
    # ...and an MQTT command that never returns gets the same bound.
    pytest.param(
        Row(Scenario(), "availability", b"offline", _shutdown_hung_command, commands=_COMMANDS),
        id="shutdown-hung-command",
    ),
    # "Realtime events": Zx bypasses the zone at once, without waiting for the next poll...
    pytest.param(
        Row(
            Scenario(),
            "zone/1",
            b'{"bypassed":true,"name":"FRONT DOOR","number":1,"state":"bypassed"}',
            _applied_at_once(_ZX_FRONT, "zone/1"),
            listener=True,
        ),
        id="s3-zone-immediate",
    ),
    # ...and Zq (closing, CL) arms the area at once.
    pytest.param(
        Row(
            Scenario(),
            "area/1",
            b'{"alarm":false,"late":false,"name":"PERIMETER","number":1,"schedule":false,"state":"armed"}',
            _applied_at_once(_ZQ_PERIMETER, "area/1"),
            listener=True,
        ),
        id="s3-area-immediate",
    ),
    # ...also while a poll is scanning: its older scan never overwrites the event's newer state.
    pytest.param(
        Row(
            Scenario(),
            "zone/1",
            b'{"bypassed":true,"name":"FRONT DOOR","number":1,"state":"bypassed"}',
            _bypass_during_poll,
            listener=True,
        ),
        id="s3-event-during-poll",
    ),
    # ...and an event taken as the poll ends, equal to its scan, wins over an older one applied during the scan.
    pytest.param(
        Row(Scenario(), "zone/1", _FRONT_NORMAL, _restore_as_poll_ends, listener=True), id="s3-event-as-poll-ends"
    ),
    # Every event from the panel's account is published, never retained, with its age.
    pytest.param(Row(Scenario(), "event", _ZA_HALL_EVENT, _alarm_event, listener=True), id="s3-event-json"),
    # "Realtime events": a late event (minutes_ago > 0) is published but never applied to state.
    pytest.param(Row(Scenario(), "zone/1", _FRONT_NORMAL, _replayed_bypass, listener=True), id="s3-replay-not-applied"),
    # Serial 3 is unauthenticated: another account's frame changes no state and reaches no topic.
    pytest.param(
        Row(Scenario(), "zone/1", _FRONT_NORMAL, _foreign_bypass, listener=True), id="s3-foreign-account-ignored"
    ),
]


@pytest.mark.parametrize("row", _ROWS)
async def test_state_topics(bridge_harness: BridgeHarness, row: Row) -> None:
    async with bridge_harness(row.scenario, listener=row.listener, commands=row.commands) as h:
        await h.broker.wait_for(f"{BASE}/availability", b"online")
        await row.drive(h)
        topic = f"{BASE}/{row.topic}"
        if row.topic == "event":
            assert Published(topic, row.payload, 1, retain=False) in h.broker.publishes
            assert topic not in h.broker.retained
        else:
            assert h.broker.retained[topic] == row.payload


async def test_event_queue_overflow(bridge_harness: BridgeHarness, caplog: pytest.LogCaptureFixture) -> None:
    """Another account's frame takes no queue slot; a full queue drops its oldest event, logged at 1, 2, 4, ... drops.

    Serial 3 is unauthenticated: a LAN peer's flood of foreign frames must not push the panel's own events out.
    """
    event = parse_s3_message(message_from_body("    1", _ZA_HALL))
    foreign = parse_s3_message(message_from_body("    2", _ZA_HALL))
    caplog.set_level(logging.WARNING, logger="pydmp.mqtt")
    async with bridge_harness() as h:  # no listener, so nothing drains the queue
        for _ in range(EVENT_QUEUE + 1):
            h.bridge._inbox.put(foreign)
        assert h.bridge._inbox.qsize() == 0
        for _ in range(EVENT_QUEUE + 8):
            h.bridge._inbox.put(event)
        assert h.bridge._inbox.qsize() == EVENT_QUEUE
    assert sum("event queue full" in record.getMessage() for record in caplog.records) == 4


def test_refresh_overlay() -> None:
    """Each refresh in flight keeps only the last event per area or zone, and ends without touching another's.

    A peer's flood of alternating Zq frames stays one entry per area. Refreshes overlap (a poll and a resync), and
    an inner one that ends first, holding equal events, must not take the outer one's record with it.
    """
    closing, opening, bypass = (
        parse_s3_message(message_from_body("    1", body)) for body in (_ZQ_PERIMETER, _ZQ_PERIMETER_OPEN, _ZX_FRONT)
    )
    overlay = RefreshOverlay()
    with overlay.during() as outer:
        with overlay.during() as inner:
            for event in (closing, opening, closing):
                overlay.record(event)
        overlay.record(opening)
        overlay.record(bypass)
    assert (list(inner), list(outer)) == ([closing], [opening, bypass])

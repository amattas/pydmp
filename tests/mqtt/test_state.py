"""State and event topics of the MQTT bridge over ``FakePanel``, ``FakeBroker`` and ``S3Client``.

Each row runs the bridge until the panel is ``online``, drives it, then checks one topic's exact bytes: the
retained payload, or for ``event`` the (never retained) publish.
"""

import dataclasses
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import pytest

from pydmp.events.frame import message_from_body
from pydmp.events.parser import parse_s3_message
from pydmp.mqtt.bridge import EVENT_QUEUE
from pydmp.mqtt.client import Will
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
    await h.bridge.stop()
    assert h.broker.publishes[-1].topic == f"{BASE}/availability"
    assert h.fake.requests[-1] == b"@    1!V0\r"


async def _shutdown_mid_refresh(h: Harness) -> None:
    h.fake.delay("?WS", 0.3)
    status_queries = sum(request.startswith(b"@    1?WS") for request in h.fake.requests)
    await h.next_poll(1)
    await h.until(lambda: sum(request.startswith(b"@    1?WS") for request in h.fake.requests) > status_queries)
    await _shutdown(h)  # a cancelled request would close the session (fail-closed) and lose the logout


async def _shutdown_mid_command(h: Harness) -> None:
    h.fake.delay("?EM", 0.3)
    assert h.broker.inject(f"{BASE}/command/set_clock", b'{"time":"2026-12-06T00:05:09"}')
    await h.until(lambda: any(request.startswith(b"@    1?EM") for request in h.fake.requests))
    await _shutdown(h)  # set_clock (?EM, then !D) ends before the logout: it may not take the lock between them
    assert list(h.fake.requests[-3:-1]) == [b"@    1?EMS0000000001\r", b"@    1!D120509120626105\r"]


_SET_CLOCK: Mapping[str, object] = {"enabled": True, "hazardous": ["set_clock"]}
_ZX_FRONT = s3_body("Zx", 't "BU', 'z 001"FRONT DOOR', 'a 001"PERIMETER')
_ZA_HALL = s3_body("Za", 't "BU', 'z 003"HALL MOTION', 'a 002"INTERIOR')
_ZA_HALL_EVENT = (
    b'{"area":2,"area_name":"INTERIOR","category":"Za","is_replay":false,"minutes_ago":0,"qualifiers":[],'
    b'"system_code":null,"type_code":"BU","user":null,"zone":3}'
)
_FRONT_NORMAL = b'{"bypassed":false,"name":"FRONT DOOR","number":1,"state":"normal"}'


async def _zone_bypassed_by_event(h: Harness) -> None:
    await h.send_s3(s3_frame(_ZX_FRONT))
    await h.broker.wait_for(f"{BASE}/zone/1", count=2)  # the poll's normal, then the event's bypassed
    assert h.clock.sleeps.count(POLL) == 1  # still waiting for the first poll interval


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
    # "Realtime events": Zx bypasses the zone at once, without waiting for the next poll.
    pytest.param(
        Row(
            Scenario(),
            "zone/1",
            b'{"bypassed":true,"name":"FRONT DOOR","number":1,"state":"bypassed"}',
            _zone_bypassed_by_event,
            listener=True,
        ),
        id="s3-zone-immediate",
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
    """A full event queue drops its oldest event; a flood of drops logs a warning at 1, 2, 4, 8, ... only."""
    event = parse_s3_message(message_from_body("    1", _ZA_HALL))
    caplog.set_level(logging.WARNING, logger="pydmp.mqtt")
    async with bridge_harness() as h:  # no listener, so nothing drains the queue
        for _ in range(EVENT_QUEUE + 8):
            h.bridge._on_event(event)
        assert h.bridge._events.qsize() == EVENT_QUEUE
    assert sum("event queue full" in record.getMessage() for record in caplog.records) == 4

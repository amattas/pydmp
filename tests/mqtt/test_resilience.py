"""Panel and broker outages of the MQTT bridge: backoff on the injected clock, full resync, terminal auth.

Every wait runs on the harness's gated ``ManualClock``: a reconnect happens only when the test advances it.
"""

import asyncio
import dataclasses
import signal
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import pytest

from pydmp import Backoff, DMPAuthenticationError, DMPError, DMPInvalidParameterError
from pydmp.mqtt.__main__ import main
from pydmp.mqtt.client import BrokerConnectionError, InboundMessage, Will
from pydmp.mqtt.state import StatePublisher
from pydmp.mqtt.topics import Topics
from tests.mqtt.conftest import BASE, POLL, BridgeHarness, Harness
from tests.mqtt.fake_broker import Published

_AVAILABILITY = f"{BASE}/availability"
_STATE_TOPICS = frozenset(
    f"{BASE}/{topic}"
    for topic in (
        "identity",
        "system",
        "area/1",
        "area/2",
        "zone/1",
        "zone/2",
        "zone/3",
        "output/001",
        "output/D01",
    )
)
_LOGIN = b"@    1!V2"
_LOGOUT = b"@    1!V0\r"
_BACK_DOOR_OPEN = b'{"bypassed":false,"name":"BACK DOOR","number":2,"state":"open"}'


def _logins(h: Harness) -> int:
    return sum(request.startswith(_LOGIN) for request in h.fake.requests)


def _republished_before_online(h: Harness, since: int) -> bool:
    """Whether every state topic was published after ``since`` and before the next ``online``."""
    later = h.broker.publishes[since:]
    online = later.index(Published(_AVAILABILITY, b"online", 1, retain=True))
    return {message.topic for message in later[:online]} >= _STATE_TOPICS


def _broker_sleeps(h: Harness) -> list[float]:
    return [delay for delay in h.clock.sleeps if delay != POLL]


async def _panel_drop(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    h.fake.drop()
    await h.broker.wait_for(_AVAILABILITY, b"offline", count=2)  # the first went out at connect
    await h.until(lambda: Backoff().initial in h.clock.sleeps)  # the supervisor's first reconnect delay
    since = len(h.broker.publishes)
    h.clock.advance(Backoff().initial)
    await h.broker.wait_for(_AVAILABILITY, b"online", count=2)
    assert _republished_before_online(h, since)
    assert _logins(h) == 2


async def _panel_down_at_start(h: Harness) -> None:
    h.fake.script("!V2", "-VB")  # busy: the first login is refused, which is retried
    await h.until(lambda: Backoff().initial in h.clock.sleeps)
    h.clock.advance(Backoff().initial)
    await h.broker.wait_for(_AVAILABILITY, b"online")
    assert _logins(h) == 2


async def _session_expired(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    h.clock.advance(Backoff().initial)  # a session that lived that long: its +V is an idle expiry
    since = len(h.broker.publishes)
    h.fake.expire_session()
    await h.broker.wait_for(f"{BASE}/output/D01", count=2)  # the resync republishes everything at once
    assert {message.topic for message in h.broker.publishes[since:]} >= _STATE_TOPICS
    assert _logins(h) == 2
    assert Published(_AVAILABILITY, b"offline", 1, retain=True) not in h.broker.publishes[since:]


async def _broker_drop(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    first_online = len(h.broker.publishes)
    delays = Backoff().delays()
    first, second = next(delays), next(delays)
    h.broker.fail_connects(1)
    h.broker.drop()
    await h.until(lambda: _broker_sleeps(h) == [first])
    h.clock.advance(first)  # refused
    await h.until(lambda: _broker_sleeps(h) == [first, second])
    since = len(h.broker.publishes)
    h.clock.advance(second)
    await h.broker.wait_for(_AVAILABILITY, b"online", count=2)
    assert _republished_before_online(h, since)
    h.broker.drop()  # a successful connect started a fresh backoff
    await h.until(lambda: _broker_sleeps(h) == [first, second, first])
    h.clock.advance(first)
    await h.broker.wait_for(_AVAILABILITY, b"online", count=3)
    will = Will(_AVAILABILITY, b"offline", 1, retain=True)
    assert [settings.will for settings in h.broker.settings] == [will] * 4
    assert (_logins(h), _LOGOUT in h.fake.requests) == (
        1,
        False,
    )  # the panel session stayed up
    assert Published(_AVAILABILITY, b"offline", 1, retain=True) not in h.broker.publishes[first_online:]


async def _broker_drop_unretained(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    h.broker.drop()
    await h.until(lambda: _broker_sleeps(h) == [Backoff().initial])
    h.clock.advance(Backoff().initial)
    await h.broker.wait_for(_AVAILABILITY, b"online", count=2)


async def _broker_outage_change(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    first = Backoff().initial
    h.broker.fail_connects(1)
    h.broker.drop()
    await h.until(lambda: _broker_sleeps(h) == [first])
    zones = tuple(dataclasses.replace(zone, status="O") if zone.number == 2 else zone for zone in h.fake.scenario.zones)
    h.fake.scenario = dataclasses.replace(h.fake.scenario, zones=zones)
    h.clock.advance(POLL)  # the poll reads the change while the broker is down; the reconnect is refused
    await h.until(lambda: h.bridge._publisher.cached(f"{BASE}/zone/2") == _BACK_DOOR_OPEN)
    assert h.broker.payloads(f"{BASE}/zone/2")[-1] != _BACK_DOOR_OPEN
    await h.until(lambda: len(_broker_sleeps(h)) == 2)
    h.clock.advance(_broker_sleeps(h)[-1])
    await h.broker.wait_for(f"{BASE}/zone/2", _BACK_DOOR_OPEN)
    await h.broker.wait_for(_AVAILABILITY, b"online", count=2)  # the republish ends with availability


async def _publish_failure(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    h.broker.fail_publishes(1)
    zones = tuple(dataclasses.replace(zone, status="O") if zone.number == 2 else zone for zone in h.fake.scenario.zones)
    h.fake.scenario = dataclasses.replace(h.fake.scenario, zones=zones)
    await h.next_poll(1)  # the poll's publish of the change fails, the connection staying up
    await h.until(lambda: _broker_sleeps(h) == [Backoff().initial])
    assert h.broker.retained[_AVAILABILITY] == b"offline"  # a clean disconnect fires no last will
    h.clock.advance(Backoff().initial)
    await h.broker.wait_for(_AVAILABILITY, b"online", count=2)
    assert h.broker.retained[f"{BASE}/zone/2"] == _BACK_DOOR_OPEN


def _stop_mid_connect(*, reconnect: bool) -> Callable[[Harness], Awaitable[None]]:
    async def drive(h: Harness) -> None:
        if reconnect:
            await h.broker.wait_for(_AVAILABILITY, b"online")
            h.fake.drop()
            await h.until(lambda: Backoff().initial in h.clock.sleeps)
        h.fake.delay("?ZX1", 0.3)  # the identity query after the login
        if reconnect:
            h.clock.advance(Backoff().initial)
        identities = 1 + reconnect
        await h.until(lambda: sum(request.startswith(b"@    1?ZX1") for request in h.fake.requests) == identities)
        await asyncio.wait_for(h.bridge.stop(), 5.0)  # bounded: the supervisor bounds its own wait too
        # The connect finished first, so the logout still went out; a reconnect's resync (ending in ?WS) did too.
        tail = (b"@    1?WS\r", _LOGOUT) if reconnect else (_LOGOUT,)
        assert tuple(h.fake.requests[-len(tail) :]) == tail

    return drive


def _terminal(error: type[DMPError], logins: int) -> Callable[[Harness], Awaitable[None]]:
    async def drive(h: Harness) -> None:
        with pytest.raises(error):
            await asyncio.wait_for(h.run, 2.0)  # bounded: a bridge that keeps retrying would never end
        assert b"online" not in h.broker.payloads(_AVAILABILITY)
        assert h.broker.publishes[-1] == Published(_AVAILABILITY, b"offline", 1, retain=True)
        assert _logins(h) == logins

    return drive


async def _auth_failed_on_reconnect(h: Harness) -> None:
    await h.broker.wait_for(_AVAILABILITY, b"online")
    h.fake.scenario = dataclasses.replace(h.fake.scenario, key="NEWKEY12")  # the key was changed at the panel
    h.fake.drop()
    await h.until(lambda: Backoff().initial in h.clock.sleeps)
    h.clock.advance(Backoff().initial)
    with pytest.raises(DMPAuthenticationError):
        await asyncio.wait_for(h.run, 2.0)
    assert _logins(h) == 2


@dataclass(frozen=True)
class Row:
    """One outage: how the test drives it, the configured key and retain, and the retained availability after."""

    drive: Callable[[Harness], Awaitable[None]]
    availability: bytes | None
    key: str | None = None
    retain: bool = True


@pytest.mark.parametrize(
    "row",
    [
        # Lost connection: offline, backoff, reconnect, resync, every state topic again, then online.
        pytest.param(Row(_panel_drop, b"online"), id="panel-drop"),
        # A panel unreachable at start is retried with the same backoff.
        pytest.param(Row(_panel_down_at_start, b"online"), id="panel-down-at-start"),
        # "Session": the panel's +V expires the session; the supervisor logs in at once and resyncs.
        pytest.param(Row(_session_expired, b"online"), id="session-expired"),
        # Backoff().delays() between attempts, fresh after each connect; the last will on every attempt.
        pytest.param(Row(_broker_drop, b"online"), id="broker-drop"),
        # retain: false covers the last will too: no retained offline outlives the reconnect's unretained online.
        pytest.param(
            Row(_broker_drop_unretained, None, retain=False),
            id="broker-drop-unretained",
        ),
        # State read while the broker is down is published on reconnect.
        pytest.param(Row(_broker_outage_change, b"online"), id="broker-outage-change"),
        # A publish that fails on a live connection publishes offline itself before the clean disconnect.
        pytest.param(Row(_publish_failure, b"online"), id="broker-publish-failure"),
        # stop() while the first connect waits for the panel: the connect ends, then the logout goes out.
        pytest.param(Row(_stop_mid_connect(reconnect=False), b"offline"), id="stop-mid-connect"),
        # ...also while the supervisor's reconnect waits for it.
        pytest.param(Row(_stop_mid_connect(reconnect=True), b"offline"), id="stop-mid-reconnect"),
        # A wrong key (-VC) is terminal: offline and run() raises, after exactly one login attempt.
        pytest.param(
            Row(_terminal(DMPAuthenticationError, 1), b"offline", key="WRONGKEY"),
            id="auth-failed-terminal",
        ),
        # A key no login can carry (over 8 bytes) is refused before any I/O, so it is never retried.
        pytest.param(
            Row(_terminal(DMPInvalidParameterError, 0), b"offline", key="TOOLONGKEY"),
            id="invalid-key-terminal",
        ),
        # ...also on a re-login after a working session.
        pytest.param(Row(_auth_failed_on_reconnect, b"offline"), id="auth-failed-on-reconnect"),
    ],
)
async def test_resilience(bridge_harness: BridgeHarness, row: Row) -> None:
    async with bridge_harness(key=row.key, retain=row.retain) as h:
        await row.drive(h)
        assert h.broker.retained.get(_AVAILABILITY) == row.availability


class _Connection:
    """A broker connection whose publish to ``hold`` waits for ``release`` and then fails as lost."""

    def __init__(self, hold: str | None = None) -> None:
        self.hold, self.release, self.closed = hold, asyncio.Event(), asyncio.Event()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        del exc

    async def publish(self, topic: str, payload: bytes, *, qos: int, retain: bool) -> None:
        del payload, qos, retain
        if topic == self.hold:
            await self.release.wait()
            raise BrokerConnectionError("connection lost")

    async def subscribe(self, topic_filter: str, *, qos: int) -> None:
        raise NotImplementedError  # the publisher alone never subscribes

    def messages(self) -> AsyncIterator[InboundMessage]:
        raise NotImplementedError  # ...nor reads

    async def wait_closed(self) -> None:
        await self.closed.wait()


async def test_late_publish_failure_spares_the_next_connection() -> None:
    """A publish that fails on a connection already replaced marks only that connection lost."""
    publisher, old, new = (
        StatePublisher(Topics(BASE), qos=1, retain=True),
        _Connection(f"{BASE}/zone/1"),
        _Connection(),
    )
    serve_old = asyncio.create_task(publisher.serve(old))
    late = asyncio.create_task(publisher.update(f"{BASE}/zone/1", b"{}"))
    await asyncio.sleep(0)  # the update is now waiting on the old connection
    old.closed.set()
    await serve_old
    serve_new = asyncio.create_task(publisher.serve(new))
    await asyncio.sleep(0)
    old.release.set()
    assert await late is False
    await asyncio.sleep(0.01)
    assert not serve_new.done()  # still serving: the old connection's failure is not the new one's
    new.closed.set()
    await serve_new


def test_ctrl_c_without_signal_handlers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the event loop has no signal handlers (Windows), Ctrl-C still ends pydmp-mqtt with status 130."""
    config = tmp_path / "bridge.yaml"
    config.write_text(
        "panel:\n  host: 127.0.0.1\n  port: 1\n  account: '1'\n  remote_key: K\n"
        "mqtt:\n  broker:\n    host: 127.0.0.1\n    port: 1\n"
    )
    probe = asyncio.new_event_loop()
    probe.close()

    def no_signal_handlers(loop: asyncio.AbstractEventLoop, signum: int, *_: object) -> None:
        if signum == signal.SIGINT:
            loop.call_later(0.2, signal.raise_signal, signal.SIGINT)  # Ctrl-C once the bridge runs
            loop.call_later(10.0, loop.stop)  # bounded: a Ctrl-C never delivered fails (RuntimeError), never hangs
        raise NotImplementedError

    monkeypatch.setattr(type(probe), "add_signal_handler", no_signal_handlers)
    # Python's own Ctrl-C handler, also when pytest started with SIGINT ignored (nohup, a backgrounded job).
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises((SystemExit, KeyboardInterrupt)) as raised:  # a KeyboardInterrupt must not end pytest
            main(["--config", str(config)])
    finally:
        signal.signal(signal.SIGINT, previous)
    assert (raised.type, getattr(raised.value, "code", None)) == (SystemExit, 130)

"""Sync facades: every public async member has a sync counterpart, and the facades work over a real socket."""

from __future__ import annotations

import inspect
import socket
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from pydmp import (
    DMPPanel,
    DMPPanelSync,
    DMPStatusServer,
    DMPStatusServerSync,
    DMPTransportSync,
    discover,
    discover_sync,
    parse_s3_message,
)
from pydmp.events.frame import message_from_body
from pydmp.model.results import ArmResult
from pydmp.session.session import Session
from pydmp.testing import Scenario
from pydmp.wire import registry
from pydmp.wire.codes import AckCode
from pydmp.wire.replies import Ack
from tests.fake_client import REFERENCE_S3_FRAME
from tests.fakes import wait_until

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydmp.events.model import EventCallback, ParsedEvent
    from pydmp.model.types import Unsubscribe
    from pydmp.testing import FakePanel


@dataclass(frozen=True)
class ParityCase:
    """One async class and its sync facade, or one coroutine function and its blocking twin."""

    name: str
    async_cls: type | Callable[..., object]
    sync_cls: type | Callable[..., object]
    aliases: dict[str, str] = field(default_factory=dict)  # async member -> sync member
    excluded: dict[str, str] = field(default_factory=dict)  # async member -> reason
    sync_only: frozenset[str] = frozenset()


PAIRS = [
    ParityCase(
        "panel",
        DMPPanel,
        DMPPanelSync,
        excluded={
            name: "get-or-create writes the registry, which only the panel loop may do; sync callers use "
            f"get_{name}(n) (1.x shims) or the read-only {name}s view"
            for name in ("area", "zone", "output")
        },
        sync_only=frozenset({"close"}),
    ),
    ParityCase(
        "transport",
        Session,
        DMPTransportSync,
        aliases={"open": "connect", "login": "connect", "logout": "disconnect"},
        excluded={
            "cursor": "an asyncio.Lock context manager cannot span sync calls",
            "wait_closed": "loop-bound: it resolves on the session loop; a sync caller cannot await it",
            "__init__": "1.x constructor binds host, key and port",
            "allow_hazardous": "the sync transport's session keeps the safe default (no hazardous command in 2.0)",
        },
    ),
    ParityCase(
        "status-server",
        DMPStatusServer,
        DMPStatusServerSync,
        excluded={"register_callback": "deprecated 1.x shim; the sync facade is new in 2.0"},
        sync_only=frozenset({"close"}),
    ),
    # SddpListener has no sync counterpart (an async iterator); discovery's blocking form is discover_sync.
    ParityCase("discover", discover, discover_sync),
]


def _public(cls: type) -> set[str]:
    return {name for name in dir(cls) if not name.startswith("_")} | {"__init__"}


def _marks(member: object) -> dict[str, object]:
    found = getattr(member, "__dict__", {})
    return {key: value for key, value in found.items() if key.startswith("__pydmp_") and key != "__pydmp_deprecated__"}


def _mismatches(case: ParityCase, name: str) -> list[str]:
    """What is wrong with the sync counterpart of the async member ``name`` (empty when it matches)."""
    sync_name = case.aliases.get(name, name)
    async_member = inspect.getattr_static(case.async_cls, name)
    sync_member = inspect.getattr_static(case.sync_cls, sync_name)
    problems = []
    if inspect.iscoroutinefunction(sync_member):
        problems.append(f"{sync_name} is a coroutine function")
    if isinstance(async_member, property) and callable(getattr(case.sync_cls, sync_name)):
        problems.append(f"{sync_name} must be a property")
    if hasattr(async_member, "__pydmp_deprecated__") != hasattr(sync_member, "__pydmp_deprecated__"):
        problems.append(f"{sync_name}: deprecated on one side only")
    if _marks(async_member) != _marks(sync_member):
        problems.append(f"{sync_name}: __pydmp_* attributes differ")
    hand_written = callable(sync_member) and not hasattr(sync_member, "__wrapped__") and name not in case.aliases
    if hand_written and inspect.signature(async_member) != inspect.signature(sync_member):
        problems.append(f"{sync_name}: signature differs")
    return problems


@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in PAIRS])
def test_sync_parity(case: ParityCase) -> None:
    if not isinstance(case.async_cls, type):
        assert inspect.iscoroutinefunction(case.async_cls)
        assert not inspect.iscoroutinefunction(case.sync_cls)
        assert inspect.signature(case.async_cls) == inspect.signature(case.sync_cls)
        return
    assert isinstance(case.sync_cls, type)
    wanted = _public(case.async_cls) - set(case.excluded)
    missing = sorted(name for name in wanted if not hasattr(case.sync_cls, case.aliases.get(name, name)))
    assert not missing, f"missing sync members: {', '.join(missing)}"
    problems = [problem for name in sorted(wanted) for problem in _mismatches(case, name)]
    assert not problems, problems
    mapped = {case.aliases.get(name, name) for name in wanted}
    unexplained = sorted(_public(case.sync_cls) - mapped - set(case.excluded) - case.sync_only)
    assert not unexplained, f"sync-only members without a reason: {unexplained}"


def _bodies(fake: FakePanel) -> list[bytes]:
    """Request bodies after ``@AAAAA``, without what ``refresh()`` reads (``?WA``/``?WB``/``?WQ`` and ``?WS``)."""
    return [frame[6:-1] for frame in fake.requests if frame[6:9] not in {b"?WA", b"?WB", b"?WQ", b"?WS"}]


def _panel(fake: FakePanel) -> DMPPanelSync:
    panel = DMPPanelSync(port=fake.port, timeout=2.0)
    panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    return panel


def _panel_control(fake: FakePanel) -> None:
    fake.script("!C01", "+C")
    fake.script("!X001", "+X")
    with _panel(fake) as panel:
        assert [area.number for area in panel.get_areas()] == [1, 2]
        assert panel.arm_areas([1], instant=True) == ArmResult(areas=(1,), bypassed=False, forced=False)
        panel.bypass_zone(1)
    assert not panel.is_connected
    assert _bodies(fake) == [b"!V2ABCD1234", b"? ", b"?ZX1", b"!C01,NNY", b"!X001", b"!V0"]


def _panel_keepalive(fake: FakePanel) -> None:
    notified: list[threading.Thread] = []
    panel = _panel(fake)
    try:
        # The next !H after the drop goes out one (minimum) interval later; it fails and disconnects.
        panel.start_keepalive(interval=1, on_disconnect=lambda _: notified.append(threading.current_thread()))
        wait_until(lambda: b"!H" in _bodies(fake))
        fake.drop()
        wait_until(lambda: notified)
        assert notified == [panel._runner._thread]
        assert not panel.is_connected
    finally:
        panel.close()


def _run_1x_script(fake: FakePanel) -> tuple[object, ...]:
    """The 1.x README sync script verbatim (host, port and key aside), plus one zone and one output call."""
    panel = DMPPanelSync(port=fake.port)
    panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    areas = panel.get_areas()
    areas[0].arm_sync()
    state = areas[0].get_state_sync()
    zone, output = panel.get_zone(1), panel.get_output(1)
    zone.bypass_sync()
    output.turn_on_sync()
    same = panel.get_area(1) is areas[0]
    shims = [(shim.number, shim.name, shim.state, repr(shim)) for shim in (areas[0], zone, output)]
    seen = (state, same, shims)
    panel.disconnect()
    panel.close()
    return seen


def _legacy_script(fake: FakePanel) -> None:
    """D19: a 1.x sync script runs unchanged on the deprecated shims, one warning per deprecated call."""
    fake.script("!C01", "+C")
    fake.script("!X001", "+X")
    fake.script("!Q001S", "+Q")
    with pytest.warns(DeprecationWarning, match=r"_sync\(\) is deprecated; use DMPPanelSync\.") as record:
        seen = _run_1x_script(fake)
    assert seen == (
        "D",
        True,
        [
            (1, "PERIMETER", "D", "<AreaSync 1: PERIMETER (D)>"),
            (1, "FRONT DOOR", "N", "<ZoneSync 1: FRONT DOOR (N)>"),
            # get_areas() ran the first refresh, which reads outputs too (Outputs ?WQ<sss>).
            (1, "SIREN", "O", "<OutputSync 1: SIREN (O)>"),
        ],
    )
    assert [str(w.message).partition(" is ")[0] for w in record] == [
        "AreaSync.arm_sync()",
        "AreaSync.get_state_sync()",
        "ZoneSync.bypass_sync()",
        "OutputSync.turn_on_sync()",
    ]
    assert _bodies(fake) == [b"!V2ABCD1234", b"? ", b"?ZX1", b"!C01,NNN", b"!X001", b"!Q001S", b"!V0"]


class _ListenerDouble:
    """A Serial 3 listener whose callbacks run on another thread, with just ``subscribe``."""

    def __init__(self) -> None:
        self.callbacks: list[EventCallback] = []

    def subscribe(self, callback: EventCallback) -> Unsubscribe:
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)

    def deliver(self, event: ParsedEvent) -> None:
        """Run every callback in a second thread, as a ``DMPStatusServerSync`` would."""
        thread = threading.Thread(target=lambda: [callback(event) for callback in list(self.callbacks)])
        thread.start()
        thread.join()


def _panel_status_server(fake: FakePanel) -> None:
    fake.script("?P=0000", "*P=----")
    fake.script("?P=0000", "*P=----")
    listener = _ListenerDouble()
    with _panel(fake) as panel:
        assert panel.check_code("1234", refresh_if_missing=False) is None  # loads the (empty) user cache
        panel.attach_status_server(listener)
        panel.attach_status_server(listener)  # idempotent
        # A user-code change (Zu) refreshes the loaded user cache: ?P= paging runs on the panel loop.
        listener.deliver(parse_s3_message(message_from_body("    1", 'Zu\\012\\t "CH\\')))
        wait_until(lambda: _bodies(fake).count(b"?P=0000") == 2)
        # apply_event runs on the facade's loop: a Zx bypass event marks zone 1 bypassed.
        assert panel.apply_event(parse_s3_message(message_from_body("    1", 'Zx\\020\\z 001"DOOR\\'))) is True
        assert panel.zones[1].state == "X"
        panel.detach_status_server(listener)
        assert listener.callbacks == []
    assert _bodies(fake) == [b"!V2ABCD1234", b"? ", b"?ZX1", b"?P=0000", b"?P=0000", b"!V0"]


def _status_server(fake: FakePanel) -> None:
    del fake
    seen: list[tuple[str | None, threading.Thread]] = []
    with DMPStatusServerSync("127.0.0.1", 0) as server:
        server.start()
        server.subscribe(lambda event: seen.append((event.category, threading.current_thread())))
        with socket.create_connection(("127.0.0.1", server.port), timeout=2) as panel_side:
            panel_side.sendall(REFERENCE_S3_FRAME)
            assert panel_side.recv(16) == b"\x02    1\x06\r"
        wait_until(lambda: seen)
        # The callback runs on the listener's loop thread, after the ACK.
        assert seen == [("Za", server._runner._thread)]
        assert server.last_event_at is not None


def _transport_request(fake: FakePanel) -> None:
    fake.script("!E001", "+E")
    idle = DMPTransportSync(fake.host, fake.scenario.account, "TESTKEY", port=fake.port)
    idle.disconnect()  # never connected: the failed logout is logged, not raised
    idle.close()
    with DMPTransportSync(fake.host, fake.scenario.account, "TESTKEY", port=fake.port, timeout=2.0) as transport:
        # Login !V2: the key goes out as exactly 8 bytes, right-padded with spaces.
        assert fake.requests == (b"@    1!V2TESTKEY \r",)
        assert transport.is_connected
        reply = transport.request(registry.SENSOR_RESET.build(selector="001"))
    assert reply == Ack(AckCode.E)
    assert not transport.is_connected
    assert fake.requests[1:] == (b"@    1!E001\r", b"@    1!V0\r")


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("scenario", "fake_panel"),
    [
        pytest.param(_panel_control, None, id="panel-control"),
        pytest.param(_panel_keepalive, None, id="panel-keepalive"),
        pytest.param(_panel_status_server, None, id="panel-status-server"),
        pytest.param(_status_server, None, id="status-server"),
        pytest.param(_legacy_script, None, id="legacy-script"),
        pytest.param(_transport_request, Scenario(key="TESTKEY "), id="transport-request"),
    ],
    indirect=["fake_panel"],
)
def test_sync_facade_over_fake(fake_panel: FakePanel, scenario: Callable[[FakePanel], None]) -> None:
    scenario(fake_panel)

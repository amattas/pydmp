"""Safety tiers (D3, D3a): the hazardous opt-in gate, secret-free wire logging, and complete tier marking.

A test-only hazardous spec, ``test_probe``, sends the harmless System status query ``?WS`` (docs/protocol.md
"System status ``?WS``"), so "allowed" proves bytes reach the fake without a dangerous body.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast
from unittest import mock

import pytest
from click.testing import CliRunner

import pydmp
import pydmp.cli as cli
from pydmp import DMPPanel, DMPPanelSync
from pydmp.cli._runner import FALLBACK_EXIT_CODE, exit_code_for, panel_command
from pydmp.exceptions import (
    DMPConnectionError,
    DMPHazardousDisabledError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
)
from pydmp.model.users import UserCode
from pydmp.safety import hazardous, iter_tiered, refuse_unless_allowed, sensitive
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.sync._adapter import _sync
from pydmp.testing import Scenario
from pydmp.testing._pages import profile_page
from pydmp.testing.frames import page
from pydmp.testing.obfuscation import render_user_row
from pydmp.wire import registry
from pydmp.wire.replies import Data
from pydmp.wire.spec import CommandSpec, Tier
from tests.safety_support import secret_returning_methods, undecorated_references

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from pydmp.cli._render import Reporter
    from pydmp.testing import FakePanel

SPEC: Final = CommandSpec(
    name="test_probe",
    template="?WS",
    tier=Tier.HAZARDOUS,
    expects=frozenset({Data}),
    reply_codes=frozenset({"WS"}),
)


async def _probe(self: DMPPanel) -> Data:
    """Send the probe through the panel's session (a hazardous member as PR 17 and PR 24 write them)."""
    return await self._require_session().expect_data(SPEC.build())


class _Probed(Protocol):
    def probe(self) -> Coroutine[object, object, Data]: ...


class _ProbedSync(Protocol):
    def probe(self) -> Data: ...


async def _probe_body(panel: DMPPanel, out: Reporter) -> None:
    """Send the hazardous probe (test-only command)."""
    reply = await cast("_Probed", panel).probe()
    out.done("probe answered", {"root": reply.root})


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register ``SPEC`` and attach ``probe`` to ``DMPPanel`` and ``DMPPanelSync`` for one test."""
    # Always registered, so the "off" rows prove the tier gate refuses, not the registry-membership check.
    monkeypatch.setattr(registry, "ALL_SPECS", (*registry.ALL_SPECS, SPEC))
    monkeypatch.setattr(
        registry, "REGISTERED_SPEC_IDS", registry.REGISTERED_SPEC_IDS | {id(SPEC)}
    )
    member = hazardous(SPEC)(_probe)
    monkeypatch.setattr(DMPPanel, "probe", member, raising=False)
    monkeypatch.setattr(DMPPanelSync, "probe", _sync(member), raising=False)
    monkeypatch.setitem(cli.cli.commands, "probe", panel_command("probe")(_probe_body))


def _probes(fake: FakePanel) -> int:
    return sum(frame.endswith(b"?WS\r") for frame in fake.requests)


async def _via_async(fake: FakePanel, *, allow: bool) -> str:
    panel = DMPPanel(port=fake.port, timeout=2.0, allow_hazardous=allow)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    try:
        return (await cast("_Probed", panel).probe()).root
    finally:
        await panel.disconnect()


def _via_sync(fake: FakePanel, *, allow: bool) -> str:
    with DMPPanelSync(port=fake.port, timeout=2.0, allow_hazardous=allow) as panel:
        panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
        return cast("_ProbedSync", panel).probe().root


async def _via_session(fake: FakePanel, *, allow: bool) -> str:
    # A forgotten decorator: the request reaches Session.request with no @hazardous method around it.
    session = Session(
        account=fake.scenario.account, pacer=IntervalPacer(0), allow_hazardous=allow
    )
    await session.open(fake.host, fake.port, timeout=2.0)
    try:
        await session.login(fake.scenario.key)
        reply = await session.request(SPEC.build())
        assert isinstance(reply, Data)
        return reply.root
    finally:
        await session.close()


def _via_cli(fake: FakePanel, *, allow: bool) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "cfg.yaml"
        scenario = fake.scenario
        cfg.write_text(
            f"panel:\n  host: {fake.host}\n  port: {fake.port}\n  account: '{scenario.account}'\n"
            f"  remote_key: '{scenario.key}'\n  timeout: 2\n"
        )
        opt_in = ["--allow-hazardous"] if allow else []
        result = CliRunner().invoke(
            cli.cli, ["-c", str(cfg), *opt_in, "probe", "--json"]
        )
    payload = json.loads(result.output)
    if result.exit_code == 0:
        return str(payload["root"])
    # Its own code from the exit-code table: never 2 (click usage errors) nor the unmapped fallback.
    assert result.exit_code == exit_code_for(DMPHazardousDisabledError(SPEC.name))
    assert result.exit_code not in {2, FALLBACK_EXIT_CODE}
    assert payload == {
        "ok": False,
        "error": "refused: test_probe is hazardous; re-run with --allow-hazardous",
    }
    raise DMPHazardousDisabledError(SPEC.name)


_SURFACES: Final[dict[str, Callable[..., str | Coroutine[object, object, str]]]] = {
    "async": _via_async,
    "sync": _via_sync,
    "cli": _via_cli,
    "session": _via_session,
}


async def _unregistered_spec(fake: FakePanel) -> None:
    # A value-equal copy of a registry spec is still not a registry spec: membership is by identity.
    copy = dataclasses.replace(registry.SYSTEM_STATUS)
    assert copy == registry.SYSTEM_STATUS
    session = Session(account=fake.scenario.account, pacer=IntervalPacer(0))
    await session.open(fake.host, fake.port, timeout=2.0)
    try:
        with pytest.raises(DMPInvalidParameterError, match="system_status"):
            await session.request(copy.build())
    finally:
        await session.close()


async def _mis_tiered_spec(fake: FakePanel) -> None:
    del fake
    with pytest.raises(TypeError, match="system_status"):
        hazardous(registry.SYSTEM_STATUS)


async def _session_non_bool(fake: FakePanel) -> None:
    # A truthy string from a config file ("0", "false") must not open the gate: the constructor rejects it.
    with pytest.raises(DMPInvalidParameterError, match="allow_hazardous"):
        Session(account=fake.scenario.account, allow_hazardous=cast("bool", "0"))


async def _async_non_bool(fake: FakePanel) -> None:
    with pytest.raises(DMPInvalidParameterError, match="allow_hazardous"):
        DMPPanel(port=fake.port, allow_hazardous=cast("bool", "false"))


async def _sync_non_bool(fake: FakePanel) -> None:
    # The refused construction must not leave its loop thread running.
    before = threading.active_count()
    with pytest.raises(DMPInvalidParameterError, match="allow_hazardous"):
        DMPPanelSync(port=fake.port, allow_hazardous=cast("bool", "0"))
    assert threading.active_count() == before


async def _gate_fails_closed(fake: FakePanel) -> None:
    # The one raise site, for any other HazardGate: only True opens it.
    del fake
    with pytest.raises(DMPHazardousDisabledError):
        refuse_unless_allowed(SPEC, allowed=cast("bool", "0"))


async def _decorator_before_connection(fake: FakePanel) -> None:
    # @hazardous refuses before any connection check or I/O: an unconnected panel still says "hazardous".
    panel = DMPPanel(port=fake.port)
    with pytest.raises(DMPHazardousDisabledError, match=r"^test_probe is hazardous"):
        await cast("_Probed", panel).probe()


_REFUSALS: Final[dict[str, Callable[[FakePanel], Coroutine[object, object, None]]]] = {
    "decorator-before-connection": _decorator_before_connection,
    "session-unregistered-spec": _unregistered_spec,
    "mis-tiered-spec-rejected-at-decoration": _mis_tiered_spec,
    "session-truthy-non-bool": _session_non_bool,
    "async-truthy-non-bool": _async_non_bool,
    "sync-truthy-non-bool": _sync_non_bool,
    "gate-truthy-non-bool": _gate_fails_closed,
}


def _run(surface: str, fake: FakePanel, *, allow: bool) -> str:
    outcome = _SURFACES[surface](fake, allow=allow)
    return asyncio.run(outcome) if asyncio.iscoroutine(outcome) else outcome


_GATE_ROWS: Final = [
    *(
        pytest.param(surface, allow, id=f"probe-{surface}-{'on' if allow else 'off'}")
        for surface in _SURFACES
        for allow in (False, True)
    ),
    *(pytest.param(row, False, id=row) for row in _REFUSALS),
]


@pytest.mark.usefixtures("probe", "rate_limit_off")
@pytest.mark.parametrize(("surface", "allow"), _GATE_ROWS)
def test_hazardous_gate(fake_panel: FakePanel, surface: str, *, allow: bool) -> None:
    # D3: a hazardous command needs the explicit opt-in on every surface; refused means nothing was sent.
    if surface in _REFUSALS:
        asyncio.run(_REFUSALS[surface](fake_panel))
        assert fake_panel.requests == ()
        return
    if allow:
        assert _run(surface, fake_panel, allow=True) == "WS"
        assert _probes(fake_panel) == 1
    else:
        with pytest.raises(
            DMPHazardousDisabledError, match=r"^test_probe is hazardous"
        ):
            _run(surface, fake_panel, allow=False)
        assert _probes(fake_panel) == 0


_LOG_USER: Final = UserCode(
    number=5,
    code="1A2B3C",
    pin="9E8D",
    profiles=(1,),
    expiration_date="000000",
    start_date="000000",
    active=True,
    send_code_to_locks=False,
    temporary=False,
    name="LOG USER",
)
_USERS: Final = Scenario(users=(_LOG_USER,))
_USER_ROW: Final = render_user_row(
    _LOG_USER, level=_USERS.firmware, account=1, key=_USERS.key
)
_WIRE_SECRET: Final = _USER_ROW[
    4:22
]  # the obfuscated code, PIN and profile bytes as the panel sends them
# The default scenario's MASTER profile row as the fake sends it, after its 3-digit number.
_PROFILE_ROWS: Final = (
    (profile_page(Scenario(), "000") or "").removeprefix("*U").split("\x1e")
)
_PROFILE_PAYLOAD: Final = next(
    row[3:] for row in _PROFILE_ROWS if row.endswith("MASTER")
)


def _sensitive(direction: str, root: str) -> str:
    """The record of a frame logged in a sensitive call: direction, root and length only."""
    return rf"{direction} {re.escape(root)}\w* \[\d+ bytes, sensitive\]"


async def _status(panel: DMPPanel) -> Data:
    return await panel._require_session().expect_data(registry.SYSTEM_STATUS.build())


async def _scoped_status(panel: DMPPanel, fake: FakePanel) -> Data:
    # A non-sensitive spec inside a @sensitive call: the reader task logs the reply with the caller's scope.
    del fake
    return await sensitive(_status)(panel)


async def _secret_reply_to_normal_request(
    panel: DMPPanel, fake: FakePanel
) -> DMPInvalidResponseError:
    # A desynced *P= answers the non-sensitive ?WS: it is delivered (and logged) as that request's reply.
    fake.script("?WS", page("P=", [_USER_ROW], "----"))
    with pytest.raises(DMPInvalidResponseError) as caught:
        await panel._require_session().request(registry.SYSTEM_STATUS.build())
    return caught.value


async def _user_codes(panel: DMPPanel, fake: FakePanel) -> list[UserCode]:
    del fake
    return await panel.get_user_codes()


async def _malformed_user_row(panel: DMPPanel, fake: FakePanel) -> list[UserCode]:
    fake.script("?P=0000", page("P=", ["0005G" + _USER_ROW[5:]], "----"))
    users = await panel.get_user_codes()
    assert users == []
    return users


async def _profiles(panel: DMPPanel, fake: FakePanel) -> object:
    del fake
    return await panel.get_user_profiles()


async def _check_code(panel: DMPPanel, fake: FakePanel) -> UserCode | None:
    user = await panel.check_code(_LOG_USER.code)
    assert user is not None
    assert user.number == _LOG_USER.number
    assert not [frame for frame in fake.requests if _LOG_USER.code.encode() in frame]
    return user


async def _reader_failure(panel: DMPPanel, fake: FakePanel) -> DMPConnectionError:
    del fake

    def broken(frame: bytes) -> Data:
        raise ValueError(
            f"invalid literal: {frame.decode()}"
        )  # a decoder bug echoing the frame it choked on

    with (
        mock.patch("pydmp.session._pump.decode_reply", broken),
        pytest.raises(DMPConnectionError) as caught,
    ):
        await panel.get_user_codes()
    return caught.value


@dataclasses.dataclass(frozen=True)
class _LogCase:
    scenario: Scenario
    action: Callable[[DMPPanel, FakePanel], Coroutine[object, object, object]]
    secrets: tuple[str, ...]
    required: tuple[str, ...] = ()


_LOG_CASES: Final = {
    # A secret-bearing reply delivered to a non-sensitive request is logged through redact().
    "secret-reply-to-normal-request": _LogCase(
        _USERS,
        _secret_reply_to_normal_request,
        (_WIRE_SECRET,),
        (r"<<< '.*\*P=<redacted>",),
    ),
    # @sensitive scope: a non-sensitive spec sent inside it is logged as root and length, reply included.
    "sensitive-scope": _LogCase(
        Scenario(),
        _scoped_status,
        (),
        (_sensitive(">>>", "?WS"), _sensitive("<<<", "*WS")),
    ),
    # ?P=<NNNN> user codes: inside get_user_codes() the request and its rows are logged as root and length.
    "p-eq-rows": _LogCase(
        _USERS,
        _user_codes,
        (_WIRE_SECRET, _LOG_USER.code, _LOG_USER.pin),
        (_sensitive(">>>", "?P="), _sensitive("<<<", "*P=")),
    ),
    # ?P=<NNNN>: a malformed row is skipped and counted; its hex reaches no record.
    "p-eq-malformed": _LogCase(
        Scenario(users=()),
        _malformed_user_row,
        (_USER_ROW[5:22],),
        (r"\*P= scan skipped 1 malformed rows",),
    ),
    # ?U<NNN> profiles: the rows are logged as root and length.
    "u-rows": _LogCase(
        Scenario(),
        _profiles,
        (_PROFILE_PAYLOAD,),
        (_sensitive(">>>", "?U"), _sensitive("<<<", "*U")),
    ),
    # Session: no command carries a user code on a !V2 session, so check_code compares locally.
    "check-code": _LogCase(_USERS, _check_code, (_LOG_USER.code, _WIRE_SECRET)),
    # Audit: a reader-task crash ends the session; the error it hands the caller names the failure, not the frame.
    "reader-failure": _LogCase(_USERS, _reader_failure, (_WIRE_SECRET,)),
}


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("row", list(_LOG_CASES))
async def test_wire_logging_redacts_secrets(
    make_fake_panel: Callable[..., FakePanel],
    caplog: pytest.LogCaptureFixture,
    row: str,
) -> None:
    case = _LOG_CASES[row]
    fake = make_fake_panel(case.scenario)
    panel = DMPPanel(port=fake.port, timeout=2.0)
    with caplog.at_level(logging.DEBUG, logger="pydmp"):
        await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
        try:
            result = await case.action(panel, fake)
        finally:
            await panel.disconnect()
    # caplog.text carries every record with its formatted traceback; repr(result) is what a caller would log.
    shown = caplog.text + repr(result)
    assert [secret for secret in case.secrets if secret in shown] == []
    assert any(record.getMessage().startswith(">>> ") for record in caplog.records)
    assert [
        pattern for pattern in case.required if not re.search(pattern, caplog.text)
    ] == []


class _ProbePanel(DMPPanel):
    probe = hazardous(SPEC)(_probe)


_SYNTHETIC: Final = """
class Panel:
    @hazardous(registry.SET_CLOCK)
    async def set_clock(self, when):
        return await self._session.expect_ack(registry.SET_CLOCK.build(when=when))

    async def sneaky(self):
        return await self._session.expect_ack(registry.SET_CLOCK.build(when=0))
"""


def _hazardous_specs_match() -> None:
    specs = sorted(
        spec.name for spec in registry.ALL_SPECS if spec.tier is Tier.HAZARDOUS
    )
    marked = sorted(
        m.spec.name
        for m in iter_tiered(DMPPanel)
        if m.tier is Tier.HAZARDOUS and m.spec is not None
    )
    assert marked == specs
    # Positive control: a hazardous member is enumerated with the very spec it sends.
    assert [m.spec for m in iter_tiered(_ProbePanel) if m.tier is Tier.HAZARDOUS] == [
        SPEC
    ]


def _ast_references_decorated() -> None:
    names = frozenset(
        name
        for name, value in vars(registry).items()
        if isinstance(value, CommandSpec) and value.tier is Tier.HAZARDOUS
    )
    root = Path(pydmp.__file__).parent
    sources = sorted([*root.glob("panel/*.py"), *root.glob("entities/*.py")])
    assert sources
    assert [
        f"{path.name}:{hit}"
        for path in sources
        for hit in undecorated_references(path.read_text(), names)
    ] == []


def _synthetic_undecorated() -> None:
    # Guards the AST checker while the 2.0 registry has no hazardous spec (ast-references-decorated is then vacuous).
    assert undecorated_references(_SYNTHETIC, frozenset({"SET_CLOCK"})) == ["sneaky:7"]


def _sensitive_returns_marked() -> None:
    returning = secret_returning_methods(DMPPanel)
    assert returning["get_user_codes"] == ["UserCode.code", "UserCode.pin"]
    marked = {m.name for m in iter_tiered(DMPPanel) if m.sensitive}
    assert sorted(set(returning) - marked) == []


def _sync_marks_equal() -> None:
    members = list(iter_tiered(DMPPanel))
    assert members
    assert list(iter_tiered(DMPPanelSync)) == members


_MARKING_CHECKS: Final[dict[str, Callable[[], None]]] = {
    "hazardous-specs-match": _hazardous_specs_match,
    "ast-references-decorated": _ast_references_decorated,
    "synthetic-undecorated": _synthetic_undecorated,
    "sensitive-returns-marked": _sensitive_returns_marked,
    "sync-marks-equal": _sync_marks_equal,
}


@pytest.mark.parametrize("check", list(_MARKING_CHECKS))
def test_tier_marking_is_complete(check: str) -> None:
    # D3a: every hazardous spec is sent only from an @hazardous member, every method returning secrets is
    # @sensitive, and the sync facade carries the same marks.
    _MARKING_CHECKS[check]()

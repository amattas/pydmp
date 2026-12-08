"""Safety tiers (D3, D3a): the hazardous opt-in gate, secret-free wire logging, and complete tier marking.

A test-only hazardous spec, ``test_probe``, sends the harmless System status query ``?WS`` (docs/protocol.md
"System status ``?WS``"), so "allowed" proves bytes reach the fake without a dangerous body. Every real hazardous
member is driven through the same gate rows from its ``HAZARDOUS_SAMPLES`` entry.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import logging
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast
from unittest import mock

import pytest
from click.testing import CliRunner

import pydmp
import pydmp.cli as cli
from pydmp import DMPPanel, DMPPanelSync
from pydmp._config import FALLBACK_EXIT_CODE, exit_code_for
from pydmp.cli._runner import panel_command
from pydmp.crypto import key_term
from pydmp.exceptions import (
    DMPConnectionError,
    DMPHazardousDisabledError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
)
from pydmp.model.snapshot import FirmwareLevel
from pydmp.model.users import UserCode
from pydmp.mqtt.commands import BINDINGS, NOT_EXPOSED
from pydmp.safety import (
    hazardous,
    is_sensitive,
    iter_tiered,
    refuse_unless_allowed,
    sensitive,
    tier_of,
)
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.sync._adapter import _sync
from pydmp.testing import Scenario
from pydmp.testing._profiles import profile_page
from pydmp.testing.frames import page
from pydmp.testing.obfuscation import render_user_row
from pydmp.testing.scenario import DEFAULT_PROFILES, TEST_USER
from pydmp.wire import registry
from pydmp.wire.encoders.profiles import encode_profile_row
from pydmp.wire.encoders.users import encode_user_row
from pydmp.wire.replies import Data
from pydmp.wire.spec import CommandSpec, Tier
from tests.fakes import CONNECT_FRAMES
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


async def _probe_body(panel: DMPPanel, out: Reporter) -> None:
    """Send the hazardous probe (test-only command)."""
    reply = await cast("_Probed", panel).probe()
    out.done("probe answered", {"root": reply.root})


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register ``SPEC`` and attach ``probe`` to ``DMPPanel`` and ``DMPPanelSync`` for one test."""
    # Always registered, so the "off" rows prove the tier gate refuses, not the registry-membership check.
    monkeypatch.setattr(registry, "ALL_SPECS", (*registry.ALL_SPECS, SPEC))
    monkeypatch.setattr(registry, "REGISTERED_SPEC_IDS", registry.REGISTERED_SPEC_IDS | {id(SPEC)})
    member = hazardous(SPEC)(_probe)
    monkeypatch.setattr(DMPPanel, "probe", member, raising=False)
    monkeypatch.setattr(DMPPanelSync, "probe", _sync(member), raising=False)
    monkeypatch.setitem(cli.cli.commands, "probe", panel_command("probe")(_probe_body))


@dataclasses.dataclass(frozen=True)
class _Sample:
    """One call of a hazardous member on every surface, and the request body it sends when allowed."""

    args: tuple[object, ...]
    kwargs: dict[str, object]
    cli_argv: tuple[str, ...]
    spec_values: dict[str, object]
    wire: bytes
    root: str | None = None  # the data root the call returns (the probe's ?WS); None for an acknowledged command
    cli_input: str = ""  # answers to the verb's hidden prompts (codes and PINs never come from argv)


# Writes (hazardous), over the default scenario (account 1, key ABCD1234, v213, TEST_USER 1 with code 1234, profile
# 1 MASTER): the CLI edits existing records, so every sample does; wire rows come from the fake's own oracle,
# session rows from the encoder.
_GATE_USER: Final = dataclasses.replace(TEST_USER, code="482913", pin="7531", name="PYDMP TEST")
_GATE_DELETE: Final = dataclasses.replace(TEST_USER, code="", pin="", profiles=(), name="")
_GATE_PROFILE: Final = dataclasses.replace(DEFAULT_PROFILES[0], arm_disarm_areas=(1,), name="PYDMP TEST")
_GATE_PROFILE_ROW: Final = (profile_page(Scenario(profiles=(_GATE_PROFILE,)), "001") or "")[2:].split("\x1e")[0]
_V213: Final = FirmwareLevel(213)


def _user_sample(args: tuple[object, ...], user: UserCode, cli_argv: tuple[str, ...], cli_input: str = "") -> _Sample:
    row = render_user_row(user, level=213, account=1, key="ABCD1234")
    encoded = encode_user_row(user, level=_V213, account=1, key_term=key_term("ABCD1234"))
    return _Sample(
        args=args,
        kwargs={},
        cli_argv=cli_argv,
        spec_values={"row": encoded},
        wire=f"!P={row}\x1e----\r".encode(),
        cli_input=cli_input,
    )


HAZARDOUS_SAMPLES: Final[dict[str, _Sample]] = {
    # Set time !D: 00:05:09 on Sunday 2026-12-06 -> hh 12, w 1; offset code 05 given, so no ?EM read.
    "set_clock": _Sample(
        args=(datetime.fromisoformat("2026-12-06T00:05:09"),),
        kwargs={"offset_code": 5},
        cli_argv=("set-clock", "--time", "2026-12-06T00:05:09", "--offset-code", "5"),
        spec_values={
            "hh": 0,
            "mm": 5,
            "ss": 9,
            "month": 12,
            "day": 6,
            "yy": 26,
            "w": 1,
            "zz": 5,
        },
        wire=b"!D120509120626105\r",
    ),
    # The code and PIN are answered at hidden, confirmed prompts.
    "write_user": _user_sample(
        (_GATE_USER,), _GATE_USER, ("write-user", "1", "--name", "PYDMP TEST", "--pin"), "482913\n" * 2 + "7531\n" * 2
    ),
    # delete_user reads ?P=0001 first, then writes the delete fill over the user's other fields.
    "delete_user": _user_sample((1,), _GATE_DELETE, ("delete-user", "1")),
    "write_profile": _Sample(
        args=(_GATE_PROFILE,),
        kwargs={},
        cli_argv=("write-profile", "1", "--name", "PYDMP TEST", "--arm-areas", "1"),
        spec_values={"row": encode_profile_row(_GATE_PROFILE, level=_V213)},
        wire=f"!U{_GATE_PROFILE_ROW}\x1e---\r".encode(),
    ),
    "forgive_user": _Sample(
        args=(9990,), kwargs={}, cli_argv=("forgive-user", "9990"), spec_values={"user": 9990}, wire=b"!E00919990\r"
    ),
}
"""Every ``@hazardous`` member of ``DMPPanel`` (check ``hazardous-samples-complete``) -> its sample call."""
_PROBE_SAMPLE: Final = _Sample(args=(), kwargs={}, cli_argv=("probe",), spec_values={}, wire=b"?WS\r", root="WS")


def _sample(member: str) -> _Sample:
    return _PROBE_SAMPLE if member == "probe" else HAZARDOUS_SAMPLES[member]


def _spec_of(member: str) -> CommandSpec:
    spec = next(m.spec for m in iter_tiered(DMPPanel) if m.name == member)
    assert spec is not None
    return spec


def _sent(fake: FakePanel, wire: bytes) -> int:
    return sum(frame.endswith(wire) for frame in fake.requests)


def _root(result: object) -> str | None:
    return result.root if isinstance(result, Data) else None


async def _via_async(fake: FakePanel, member: str, *, allow: bool) -> str | None:
    panel = DMPPanel(port=fake.port, timeout=2.0, allow_hazardous=allow)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    sample = _sample(member)
    try:
        return _root(await getattr(panel, member)(*sample.args, **sample.kwargs))
    finally:
        await panel.disconnect()


def _via_sync(fake: FakePanel, member: str, *, allow: bool) -> str | None:
    sample = _sample(member)
    with DMPPanelSync(port=fake.port, timeout=2.0, allow_hazardous=allow) as panel:
        panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
        return _root(getattr(panel, member)(*sample.args, **sample.kwargs))


async def _via_session(fake: FakePanel, member: str, *, allow: bool) -> str | None:
    # A forgotten decorator: the request reaches Session.request with no @hazardous method around it.
    session = Session(account=fake.scenario.account, pacer=IntervalPacer(0), allow_hazardous=allow)
    await session.open(fake.host, fake.port, timeout=2.0)
    try:
        await session.login(fake.scenario.key)
        return _root(await session.request(_spec_of(member).build(**_sample(member).spec_values)))
    finally:
        await session.close()


def _via_cli(fake: FakePanel, member: str, *, allow: bool) -> str | None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "cfg.yaml"
        scenario = fake.scenario
        cfg.write_text(
            f"panel:\n  host: {fake.host}\n  port: {fake.port}\n  account: '{scenario.account}'\n"
            f"  remote_key: '{scenario.key}'\n  timeout: 2\n"
        )
        opt_in = ["--allow-hazardous"] if allow else []
        sample = _sample(member)
        argv = ["-c", str(cfg), *opt_in, *sample.cli_argv, "--json"]
        result = CliRunner().invoke(cli.cli, argv, input=sample.cli_input)
    payload = json.loads(result.stdout)  # prompts go to stderr
    if result.exit_code == 0:
        root: object = payload.get("root")
        assert root is None or isinstance(root, str)
        return root
    # Its own code from the exit-code table: never 2 (click usage errors) nor the unmapped fallback.
    name = _spec_of(member).name
    assert result.exit_code == exit_code_for(DMPHazardousDisabledError(name))
    assert result.exit_code not in {2, FALLBACK_EXIT_CODE}
    assert payload == {
        "ok": False,
        "error": f"refused: {name} is hazardous; re-run with --allow-hazardous",
    }
    raise DMPHazardousDisabledError(name)


_SURFACES: Final[dict[str, Callable[..., str | Coroutine[object, object, str | None] | None]]] = {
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


def _run(surface: str, fake: FakePanel, member: str, *, allow: bool) -> str | None:
    outcome = _SURFACES[surface](fake, member, allow=allow)
    return asyncio.run(outcome) if asyncio.iscoroutine(outcome) else outcome


_GATE_ROWS: Final = [
    *(
        pytest.param(member, surface, allow, id=f"{member}-{surface}-{'on' if allow else 'off'}")
        for member in ("probe", *HAZARDOUS_SAMPLES)
        for surface in _SURFACES
        for allow in (False, True)
    ),
    *(pytest.param(row, None, False, id=row) for row in _REFUSALS),
]


@pytest.mark.usefixtures("probe", "rate_limit_off")
@pytest.mark.parametrize(("member", "surface", "allow"), _GATE_ROWS)
def test_hazardous_gate(fake_panel: FakePanel, member: str, surface: str | None, *, allow: bool) -> None:
    # D3: a hazardous command needs the explicit opt-in on every surface; refused means nothing was sent.
    if surface is None:
        asyncio.run(_REFUSALS[member](fake_panel))
        assert fake_panel.requests == ()
        return
    sample = _sample(member)
    if allow:
        assert _run(surface, fake_panel, member, allow=True) == sample.root
        assert _sent(fake_panel, sample.wire) == 1
    else:
        with pytest.raises(DMPHazardousDisabledError, match=rf"^{_spec_of(member).name} is hazardous"):
            _run(surface, fake_panel, member, allow=False)
        # Not even a read: only the connection's own frames (login, identity, logout).
        assert [frame for frame in fake_panel.requests[CONNECT_FRAMES:] if not frame.endswith(b"!V0\r")] == []


_LOG_USER: Final = UserCode(
    number=5,
    code="918273",  # BCD, as the panel stores it: a non-decimal digit means a row that did not decode
    pin="6450",
    profiles=(1,),
    expiration_date="000000",
    start_date="000000",
    active=True,
    send_code_to_locks=False,
    temporary=False,
    name="LOG USER",
)
_USERS: Final = Scenario(users=(_LOG_USER,))
_USER_ROW: Final = render_user_row(_LOG_USER, level=_USERS.firmware, account=1, key=_USERS.key)
_WIRE_SECRET: Final = _USER_ROW[4:22]  # the obfuscated code, PIN and profile bytes as the panel sends them
# The default scenario's MASTER profile row as the fake sends it, after its 3-digit number.
_PROFILE_ROWS: Final = (profile_page(Scenario(), "000") or "").removeprefix("*U").split("\x1e")
_PROFILE_PAYLOAD: Final = next(row[3:] for row in _PROFILE_ROWS if row.endswith("MASTER"))


def _sensitive(direction: str, root: str) -> str:
    """The record of a frame logged in a sensitive call: direction, root and length only."""
    return rf"{direction} {re.escape(root)} \[\d+ bytes, sensitive\]"


async def _status(panel: DMPPanel) -> Data:
    return await panel._require_session().expect_data(registry.SYSTEM_STATUS.build())


async def _scoped_status(panel: DMPPanel, fake: FakePanel) -> Data:
    # A non-sensitive spec inside a @sensitive call: the reader task logs the reply with the caller's scope.
    del fake
    return await sensitive(_status)(panel)


async def _secret_reply_to_normal_request(panel: DMPPanel, fake: FakePanel) -> DMPInvalidResponseError:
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


_LOG_WRITE: Final = dataclasses.replace(_LOG_USER, number=6, code="482913", pin="7531", name="LOG WRITE")


async def _write_user(panel: DMPPanel, fake: FakePanel) -> None:
    await panel.write_user(_LOG_WRITE)
    assert fake.scenario.users[-1] == dataclasses.replace(_LOG_WRITE, pin="")  # MASTER grants no PIN ("Writes" [F])


async def _reader_failure(panel: DMPPanel, fake: FakePanel) -> DMPConnectionError:
    del fake

    def broken(frame: bytes) -> Data:
        raise ValueError(f"invalid literal: {frame.decode()}")  # a decoder bug echoing the frame it choked on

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
    # Writes (hazardous): the !P= body and its *P= scan are logged as root and length only.
    "write-user-body": _LogCase(
        _USERS,
        _write_user,
        (
            _LOG_WRITE.code,
            _LOG_WRITE.pin,
            render_user_row(_LOG_WRITE, level=_USERS.firmware, account=1, key=_USERS.key)[4:22],
            _WIRE_SECRET,
        ),
        (_sensitive(">>>", "!P="), _sensitive("<<<", "*P=")),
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
    panel = DMPPanel(port=fake.port, timeout=2.0, allow_hazardous=True)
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
    assert [pattern for pattern in case.required if not re.search(pattern, caplog.text)] == []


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
    specs = sorted(spec.name for spec in registry.ALL_SPECS if spec.tier is Tier.HAZARDOUS)
    # A spec may back several members (write_user and delete_user both send WRITE_USER).
    marked = sorted({m.spec.name for m in iter_tiered(DMPPanel) if m.tier is Tier.HAZARDOUS and m.spec is not None})
    assert marked == specs
    # Positive control: a hazardous member is enumerated with the very spec it sends.
    assert [m.spec for m in iter_tiered(_ProbePanel) if m.name == "probe"] == [SPEC]


def _ast_references_decorated() -> None:
    names = frozenset(
        name
        for name, value in vars(registry).items()
        if isinstance(value, CommandSpec) and value.tier is Tier.HAZARDOUS
    )
    root = Path(pydmp.__file__).parent
    sources = sorted([*root.glob("panel/*.py"), *root.glob("entities/*.py")])
    assert sources
    assert [f"{path.name}:{hit}" for path in sources for hit in undecorated_references(path.read_text(), names)] == []


def _synthetic_undecorated() -> None:
    # Positive control for the AST checker behind ast-references-decorated: it must flag an undecorated sender.
    assert undecorated_references(_SYNTHETIC, frozenset({"SET_CLOCK"})) == ["sneaky:7"]


def _hazardous_samples_complete() -> None:
    # A hazardous member without a sample would get no test_hazardous_gate row: fail, never skip.
    hazardous = sorted(m.name for m in iter_tiered(DMPPanel) if m.tier is Tier.HAZARDOUS)
    assert hazardous == sorted(HAZARDOUS_SAMPLES)


def _sensitive_returns_marked() -> None:
    returning = secret_returning_methods(DMPPanel)
    assert returning["get_user_codes"] == ["UserCode.code", "UserCode.pin"]
    marked = {m.name for m in iter_tiered(DMPPanel) if m.sensitive}
    assert sorted(set(returning) - marked) == []


def _sync_marks_equal() -> None:
    members = list(iter_tiered(DMPPanel))
    assert members
    assert list(iter_tiered(DMPPanelSync)) == members


def _mqtt_bindings() -> None:
    # Every hazardous member is decided for MQTT: bound (and then gated per command) or listed as not exposed.
    members = {binding.method: inspect.getattr_static(DMPPanel, binding.method) for binding in BINDINGS.values()}
    hazardous_members = {m.name for m in iter_tiered(DMPPanel) if m.tier is Tier.HAZARDOUS}
    bound = {name for name, member in members.items() if tier_of(member) is Tier.HAZARDOUS}
    assert hazardous_members == bound | set(NOT_EXPOSED)
    assert not bound & set(NOT_EXPOSED)
    assert [name for name, member in members.items() if is_sensitive(member)] == []


_MARKING_CHECKS: Final[dict[str, Callable[[], None]]] = {
    "hazardous-specs-match": _hazardous_specs_match,
    "ast-references-decorated": _ast_references_decorated,
    "synthetic-undecorated": _synthetic_undecorated,
    "sensitive-returns-marked": _sensitive_returns_marked,
    "sync-marks-equal": _sync_marks_equal,
    "hazardous-samples-complete": _hazardous_samples_complete,
    "mqtt-bindings": _mqtt_bindings,
}


@pytest.mark.parametrize("check", list(_MARKING_CHECKS))
def test_tier_marking_is_complete(check: str) -> None:
    # D3a: every hazardous spec is sent only from an @hazardous member, every method returning secrets is
    # @sensitive, and the sync facade carries the same marks.
    _MARKING_CHECKS[check]()

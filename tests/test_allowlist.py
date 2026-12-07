"""The command allow-list: field validators and registry integrity (docs/protocol.md "Do not send")."""

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from string import Formatter
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pydmp import DMPPanel
from pydmp.exceptions import DMPInvalidParameterError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.model.users import UserProfile
from pydmp.testing import FakePanel
from pydmp.testing.obfuscation import KAT_ROWS
from pydmp.wire import fields, registry
from pydmp.wire.encoders.users import (
    encode_areas_mask,
    encode_profile_row,
    encode_user_row,
    validate_user_write,
)
from pydmp.wire.fields import Choice, Digits
from pydmp.wire.spec import CommandSpec, Request, Tier
from tests.fakes import CONNECT_FRAMES

# docs/protocol.md "Do not send", "Session commands > Not for general use" and the never-logged
# programming pages ("Programming pages"): no spec template may start with any of these, at any tier.
# Tier 3 (D3: initialize !E004-!E007, !E010, every = write) is banned at every tier; !E014 lockdown stays banned
# until a bench capture exists (docs/protocol.md open item 10).
_NEVER_SEND = (
    "=", "!!", "!RU", "!RZ", "!RL", "!G", "!T", "!V3", "!I", "!N", "!S", "!Z",
    "!K", "!B", "?ZZ", "?ZI", "?Zn", "!E004", "!E005", "!E006", "!E007", "!E010", "!E014",
)  # fmt: skip
# Prefixes only the exact specs of APPROVED_GATED_SPECS may use: door access (never !J00), keypad message, set
# time ("!D only with every field validated client-side") and the hazardous writes ("Writes", "Do not send").
_GATED_PREFIXES = ("!J", "!M", "!D", "!P=", "!U", "!E009")
HAZARDOUS_ONLY_PREFIXES: frozenset[str] = frozenset({"!D", "!P=", "!U", "!E009"})
"""A spec is ``Tier.HAZARDOUS`` exactly when its template starts with one of these."""
APPROVED_GATED_SPECS: dict[str, tuple[str, Tier]] = {
    "DOOR_ACCESS": ("!J{door}", Tier.NORMAL),
    "KEYPAD_MESSAGE": ("!M{keypad}{length}{text}", Tier.NORMAL),
    "KEYPAD_CLEAR": ("!M{keypad}01^" + " " * 15, Tier.NORMAL),
    "SET_CLOCK": ("!D{hh}{mm}{ss}{month}{day}{yy}{w}{zz}", Tier.HAZARDOUS),
    "WRITE_USER": ("!P={row}----", Tier.HAZARDOUS),
    "WRITE_PROFILE": ("!U{row}---", Tier.HAZARDOUS),
    "FORGIVE_USER": ("!E0091{user}", Tier.HAZARDOUS),
}
"""Registry constant name -> its exact template and tier; the relaxation is by spec, never by tier."""
_E_TEMPLATES = frozenset({"!E{selector}", APPROVED_GATED_SPECS["FORGIVE_USER"][0]})
"""Every ``!E`` template: sensor reset's (selector field fixed to ``001``) and forgive user's, selectors literal."""


def _placeholders(template: str) -> list[str]:
    return [name for _, name, _, _ in Formatter().parse(template) if name is not None]


def _approved(spec: CommandSpec) -> bool:
    return any(
        getattr(registry, name, None) is spec and (spec.template, spec.tier) == entry
        for name, entry in APPROVED_GATED_SPECS.items()
    )


def _gated_offenders(specs: tuple[CommandSpec, ...]) -> dict[str, list[str]]:
    return {
        "gated prefix outside APPROVED_GATED_SPECS": [
            s.name
            for s in specs
            if s.template.startswith(_GATED_PREFIXES) and not _approved(s)
        ],
        "APPROVED_GATED_SPECS entry not in ALL_SPECS as listed": [
            name
            for name, entry in APPROVED_GATED_SPECS.items()
            if not any(
                getattr(registry, name, None) is s and (s.template, s.tier) == entry
                for s in specs
            )
        ],
    }


def _registry_offenders() -> dict[str, list[str]]:
    specs = registry.ALL_SPECS
    module_specs = [
        value for value in vars(registry).values() if isinstance(value, CommandSpec)
    ]
    names = [spec.name for spec in specs]
    sensor_reset_fields = (Choice("selector", frozenset({"001"})),)
    report = {
        **_gated_offenders(specs),
        "never-send prefix": [
            s.name for s in specs if s.template.startswith(_NEVER_SEND)
        ],
        # "Do not send": an !E selector is truncated to 8 bits, so no spec may take a free one.
        "free !E selector": [
            s.name
            for s in specs
            if s.template.startswith("!E")
            and not (s is registry.SENSOR_RESET and s.fields == sensor_reset_fields)
            and not (s.tier is Tier.HAZARDOUS and s.template[2:5].isdigit())
        ],
        "!E template off the allow-list": [
            s.name
            for s in specs
            if s.template.startswith("!E") and s.template not in _E_TEMPLATES
        ],
        "placeholders != fields": [
            s.name
            for s in specs
            if _placeholders(s.template) != [f.name for f in s.fields]
        ],
        "duplicate names": sorted({name for name in names if names.count(name) > 1}),
        "module spec missing from ALL_SPECS": [
            s.name for s in module_specs if not any(s is a for a in specs)
        ],
        "ALL_SPECS entry repeated or not module-level": [
            s.name
            for s in specs
            if sum(s is m for m in module_specs) != 1 or sum(s is a for a in specs) != 1
        ],
        "Tier.HAZARDOUS iff a HAZARDOUS_ONLY_PREFIXES prefix": [
            s.name
            for s in specs
            if (s.tier is Tier.HAZARDOUS)
            != s.template.startswith(tuple(HAZARDOUS_ONLY_PREFIXES))
        ],
        "frame control byte": [
            s.name for s in specs if any(char in s.template for char in "\r\n\x02\x00")
        ],
    }
    return {key: offenders for key, offenders in report.items() if offenders}


def test_registry_is_the_allow_list() -> None:
    assert _registry_offenders() == {}


def _build(spec_name: str, **values: object) -> Callable[[], object]:
    return lambda: getattr(registry, spec_name).build(**values)


async def _connected(
    fake: FakePanel, call: Callable[[DMPPanel], Awaitable[object]]
) -> object:
    panel = DMPPanel(port=fake.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    try:
        return await call(panel)
    finally:
        await panel.disconnect()


def _on_panel(call: Callable[[DMPPanel], Awaitable[object]]) -> Callable[[], object]:
    """Run ``call`` on a panel (hazardous allowed) logged in to a fresh fake; only the logout may follow the login."""

    def attempt() -> object:
        with FakePanel() as fake:
            try:
                return asyncio.run(_connected(fake, call))
            finally:
                assert fake.requests[CONNECT_FRAMES:] == (b"@    1!V0\r",)
                assert fake.take_violations() == ()

    return attempt


_NO_FLAGS: dict[str, object] = {"bypass": False, "force": False}
_SET_TIME: dict[str, object] = {
    "hh": 0,
    "mm": 0,
    "ss": 0,
    "month": 1,
    "day": 1,
    "yy": 26,
    "w": 1,
}
_V213: FirmwareLevel = FirmwareLevel(213)
_WRITE_USER = KAT_ROWS[1].user
_WRITE_PROFILE = UserProfile(
    number=99,
    arm_disarm_areas=(),
    access_areas=(),
    output_group=0,
    menu_options=(0, 0, 0, 0),
    schedules=(),
    rearm_delay=0,
    inactive_audit_days=0,
    private_doors=(),
    name="PYDMP TEST",
)


def _encode_user(**changes: Any) -> Callable[[], object]:
    user = dataclasses.replace(_WRITE_USER, **changes)
    return lambda: encode_user_row(user, level=_V213, account=1, key_term=0)


def _encode_profile(**changes: Any) -> Callable[[], object]:
    return lambda: encode_profile_row(
        dataclasses.replace(_WRITE_PROFILE, **changes), level=_V213
    )


@pytest.mark.parametrize(
    ("attempt", "raises", "probe"),
    [
        # "Do not send": initialise, lockdown and any !E selector off the allow-list (8-bit truncation).
        pytest.param(
            _build("SENSOR_RESET", selector="004"),
            DMPInvalidParameterError,
            "004",
            id="e004-initialise-users",
        ),
        pytest.param(
            _build("SENSOR_RESET", selector="014"),
            DMPInvalidParameterError,
            "014",
            id="e014-lockdown",
        ),
        pytest.param(
            _build("SENSOR_RESET", selector="257"),
            DMPInvalidParameterError,
            "257",
            id="e257-aliases-e001",
        ),
        pytest.param(
            _build("SENSOR_RESET", selector="260"),
            DMPInvalidParameterError,
            "260",
            id="e260-aliases-e004",
        ),
        pytest.param(
            _build("SENSOR_RESET", selector="1"),
            DMPInvalidParameterError,
            None,
            id="e1-not-zero-padded",
        ),
        # "Writes": a user number above 9999 hangs the panel; "?U<NNN>": never send a profile above 100.
        pytest.param(
            _build("USER_CODES", user=10000),
            DMPInvalidParameterError,
            "10000",
            id="user-10000",
        ),
        pytest.param(
            _build("USER_PROFILES", profile=101),
            DMPInvalidParameterError,
            "101",
            id="profile-101",
        ),
        # Write rows are encoded before any Request exists: "Writes" (a user above 9999 hangs the parse loop, a
        # profile above 100 desynchronises it), "Panel prerequisites and limits" (users 0001-9999), "?P=" (profiles
        # 1-4), "?U" (32-area masks), "Framing > Reply" (a name ends at 0x1E: one inside would start the next row).
        pytest.param(
            _encode_user(number=10000),
            DMPInvalidParameterError,
            "10000",
            id="write-user-10000",
        ),
        pytest.param(
            _encode_user(number=0), DMPInvalidParameterError, None, id="write-user-0"
        ),
        pytest.param(
            _encode_profile(number=101),
            DMPInvalidParameterError,
            "101",
            id="write-profile-101",
        ),
        pytest.param(
            _encode_user(profiles=(1, 2, 3, 4, 5)),
            DMPInvalidParameterError,
            None,
            id="profile-slot-5",
        ),
        pytest.param(
            lambda: encode_areas_mask([1, 33]),
            DMPInvalidParameterError,
            "33",
            id="mask-area-33",
        ),
        pytest.param(
            _encode_user(name="AB\x1e0002"),
            DMPInvalidParameterError,
            "AB\x1e0002",
            id="name-with-1e",
        ),
        # "Writes": a decoded code of AA... keeps the old code and all F deletes it, so a written code is 4-6 digits
        # (project rule); the panel's forbidden values (0, 984, 6653, 2313, 8144) are refused by the client.
        pytest.param(
            lambda: validate_user_write(
                dataclasses.replace(_WRITE_USER, code="AAAAAA"), ()
            ),
            DMPInvalidParameterError,
            "AAAAAA",
            id="code-non-digit",
        ),
        pytest.param(
            lambda: validate_user_write(
                dataclasses.replace(_WRITE_USER, code="0984"), ()
            ),
            DMPInvalidParameterError,
            "0984",
            id="code-forbidden",
        ),
        # Do not send > !E009<p><uuuu>: user 0000 clears every user.
        pytest.param(
            _build("FORGIVE_USER", user=0),
            DMPInvalidParameterError,
            None,
            id="forgive-0000",
        ),
        # "Outputs !Q": favorites F01-F20 (above alias wireless outputs); doors are D01-D96.
        pytest.param(
            _build("SET_OUTPUT", output="F21", mode="S"),
            DMPInvalidParameterError,
            "F21",
            id="favorite-F21",
        ),
        pytest.param(
            _build("SET_OUTPUT", output="D00", mode="S"),
            DMPInvalidParameterError,
            "D00",
            id="door-D00",
        ),
        # "Arm !C" / "Disarm !O": 2-digit areas, 00 matches nothing, capacity 32.
        pytest.param(
            _build("DISARM", areas=[1, 0]),
            DMPInvalidParameterError,
            "[1, 0]",
            id="area-00",
        ),
        pytest.param(
            _build("ARM", areas=[1, 33], instant=False, **_NO_FLAGS),
            DMPInvalidParameterError,
            "33",
            id="area-33",
        ),
        pytest.param(
            _build("DISARM", areas=[]), DMPInvalidParameterError, None, id="area-empty"
        ),
        pytest.param(
            _build("DISARM", areas=[2, 2]),
            DMPInvalidParameterError,
            "[2, 2]",
            id="area-duplicate",
        ),
        # "Login !V2": the key is exactly 8 bytes; a trailing CR would end the frame ("Framing").
        pytest.param(
            _build("LOGIN", key="ABCDEFGHI"),
            DMPInvalidParameterError,
            "ABCDEFGHI",
            id="key-9-chars",
        ),
        pytest.param(
            _build("LOGIN", key="ABCD123\r"),
            DMPInvalidParameterError,
            "ABCD123",
            id="key-control-char",
        ),
        # "Outputs !Q": the panel never rejects on M, so the client validates it.
        pytest.param(
            _build("SET_OUTPUT", output=1, mode="X"),
            DMPInvalidParameterError,
            "X",
            id="output-mode-X",
        ),
        pytest.param(
            _build("SET_OUTPUT", output=1, mode="W"),
            DMPInvalidParameterError,
            "W",
            id="output-mode-W-read-only",
        ),
        # "Outputs !Q": 000 is the alarm-silence selector, sent only as SILENCE_ALARM; Gnn groups reply -Q.
        pytest.param(
            _build("SET_OUTPUT", output="000", mode="O"),
            DMPInvalidParameterError,
            "000",
            id="output-000",
        ),
        pytest.param(
            _build("SET_OUTPUT", output="G01", mode="S"),
            DMPInvalidParameterError,
            "G01",
            id="group-G01",
        ),
        # "Arm !C": always send three flags; no other field exists.
        pytest.param(
            _build("ARM", areas=[1], **_NO_FLAGS),
            DMPInvalidParameterError,
            None,
            id="arm-missing-instant",
        ),
        pytest.param(
            _build("ARM", areas=[1], instant=False, delay=True, **_NO_FLAGS),
            DMPInvalidParameterError,
            None,
            id="arm-unknown-field",
        ),
        # No path around CommandSpec.build: direct construction, or a copy that swaps the body or values.
        pytest.param(
            lambda: Request(registry.LOGOUT, (), object()),
            TypeError,
            None,
            id="request-direct-construction",
        ),
        pytest.param(
            lambda: dataclasses.replace(registry.LOGOUT.build(), body="!E004"),
            ValueError,
            None,
            id="request-replace-body",
        ),
        pytest.param(
            lambda: dataclasses.replace(
                registry.SENSOR_RESET.build(selector="001"),
                values=(("selector", "260"),),
            ),
            DMPInvalidParameterError,
            "260",
            id="request-replace-values",
        ),
        # ... nor around the encoders: a copy of an encoded row cannot swap its text (user 10000 hangs "Writes").
        pytest.param(
            lambda: dataclasses.replace(
                _encode_user()(), text="10000" + "Z" * 40 + "\x1e"
            ),
            ValueError,
            None,
            id="row-replace-text",
        ),
        # "Get time / event history": window bounds are 0-65535 minutes, buffer S or D; ?EI takes 5 digits.
        pytest.param(
            _build("EVENT_WINDOW", buffer="S", older=65536, newer=0),
            DMPInvalidParameterError,
            "65536",
            id="event-window-minutes-65536",
        ),
        pytest.param(
            _build("EVENT_WINDOW", buffer="X", older=60, newer=0),
            DMPInvalidParameterError,
            None,
            id="event-buffer-X",
        ),
        pytest.param(
            _build("EVENT_ROWS", index=100000),
            DMPInvalidParameterError,
            "100000",
            id="event-rows-100000",
        ),
        # "Door access !J<NN>": never !J00 (out-of-bounds write); 2-digit doors up to 96.
        pytest.param(
            _build("DOOR_ACCESS", door=0), DMPInvalidParameterError, None, id="door-00"
        ),
        pytest.param(
            _build("DOOR_ACCESS", door=97), DMPInvalidParameterError, "97", id="door-97"
        ),
        # "Panel prerequisites and limits" / "Programming pages": areas 1-32, devices 01-96.
        pytest.param(
            _build("AREA_PROGRAMMING", start=33),
            DMPInvalidParameterError,
            "33",
            id="area-programming-33",
        ),
        pytest.param(
            _build("DEVICE_PROGRAMMING", start=97),
            DMPInvalidParameterError,
            "97",
            id="device-programming-97",
        ),
        # "Keypad message": 00 is the printer (-MC on v213), not offered; keypads are 01-16.
        pytest.param(
            _build("KEYPAD_MESSAGE", keypad=0, length=2, text="HI"),
            DMPInvalidParameterError,
            None,
            id="keypad-00",
        ),
        # Panel path, nothing sent: a CR in keypad text would end the frame (Framing > Request); "^" is the
        # keypad clear sentinel (Keypad message).
        pytest.param(
            _on_panel(lambda panel: panel.keypad_message(1, "HELLO\rX")),
            DMPInvalidParameterError,
            "HELLO",
            id="keypad-text-CR (Framing > Request)",
        ),
        pytest.param(
            _on_panel(lambda panel: panel.keypad_message(1, "HELLO^")),
            DMPInvalidParameterError,
            "HELLO",
            id="keypad-text-caret (Keypad message: clear sentinel)",
        ),
        # "Set time !D": zz is 00-23; the hour is 0-23 (Hour12 encodes it), and the panel replies +D to anything.
        pytest.param(
            _build("SET_CLOCK", **_SET_TIME, zz=24),
            DMPInvalidParameterError,
            None,
            id="set-time-zz-24",
        ),
        pytest.param(
            _build("SET_CLOCK", **{**_SET_TIME, "hh": 24}, zz=5),
            DMPInvalidParameterError,
            None,
            id="set-time-hh-24",
        ),
        # Panel path, hazardous allowed, nothing sent (not even ?EM): wall time must be naive and in 2000-2099 (YY).
        pytest.param(
            _on_panel(
                lambda panel: panel.set_clock(
                    datetime(2026, 12, 6, 0, 5, 9, tzinfo=UTC)
                )
            ),
            DMPInvalidParameterError,
            None,
            id="set-time-aware (Set time !D: panel-local wall time)",
        ),
        pytest.param(
            _on_panel(
                lambda panel: panel.set_clock(
                    datetime.fromisoformat("2100-01-01T00:00:00")
                )
            ),
            DMPInvalidParameterError,
            "2100",
            id="set-time-year-2100 (Set time !D: YY)",
        ),
    ],
)
@pytest.mark.usefixtures("rate_limit_off")
def test_allowlist_rejects(
    attempt: Callable[[], object], raises: type[Exception], probe: str | None
) -> None:
    with pytest.raises(raises) as exc_info:
        attempt()
    if raises is TypeError:
        assert "CommandSpec.build" in str(exc_info.value)
    if raises is DMPInvalidParameterError:
        assert isinstance(exc_info.value, ValueError)
        assert probe is None or probe not in str(exc_info.value)


@st.composite
def _digits_fields(draw: st.DrawFn) -> Digits:
    width = draw(st.integers(1, 5))
    lo = draw(st.integers(0, 10**width - 1))
    hi = draw(st.integers(lo, 10**width - 1))
    return Digits("n", width, lo, hi)


def _digits_property(data: st.DataObject) -> None:
    # Framing/Request: panel parsers read a space as 0 and do not reject non-digits, so only an exact
    # run of ASCII digits for an in-range int may ever be rendered.
    field = data.draw(_digits_fields())
    value = data.draw(
        st.one_of(st.integers(-(10**6), 10**6), st.booleans(), st.text(max_size=6))
    )
    valid = (
        isinstance(value, int)
        and not isinstance(value, bool)
        and field.lo <= value <= field.hi
    )
    if valid:
        rendered = field.render(value)
        assert len(rendered) == field.width
        assert rendered.isascii()
        assert rendered.isdigit()
        assert int(rendered) == value
    else:
        with pytest.raises(DMPInvalidParameterError) as exc_info:
            field.render(value)
        assert isinstance(exc_info.value, ValueError)


_PRINTABLE = st.characters(min_codepoint=0x20, max_codepoint=0x7E)


def _text_property(data: st.DataObject) -> None:
    # Framing/Request: CR ends a frame, STX restarts it, so caller text must be printable ASCII; "Keypad
    # message": upper-case, space-padded to the width. Non-ASCII is refused before upper() (which can grow "ß").
    width = data.draw(st.integers(1, 20))
    forbidden = data.draw(st.text(alphabet="^~|#", max_size=2))
    field = fields.Text("text", width, forbidden=forbidden)
    value = data.draw(
        st.one_of(
            st.text(_PRINTABLE, max_size=width + 2),
            st.text(max_size=width + 2),
            st.integers(),
            st.none(),
        )
    )
    if (
        isinstance(value, str)
        and all(" " <= char <= "~" for char in value)
        and len(value) <= width
        and not set(value) & set(forbidden)
    ):
        rendered = field.render(value)
        assert len(rendered) == width
        assert all(" " <= char <= "~" for char in rendered)
        assert rendered.rstrip(" ") == value.upper().rstrip(" ")
    else:
        with pytest.raises(DMPInvalidParameterError) as exc_info:
            field.render(value)
        assert isinstance(exc_info.value, ValueError)


_FIELD_PROPERTIES: dict[str, Callable[[st.DataObject], None]] = {
    "digits": _digits_property,
    "text": _text_property,
}


@pytest.mark.parametrize("kind", list(_FIELD_PROPERTIES))
@given(data=st.data())
def test_fields_are_exact_width(kind: str, data: st.DataObject) -> None:
    _FIELD_PROPERTIES[kind](data)

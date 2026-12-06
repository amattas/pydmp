"""The command allow-list: field validators and registry integrity (docs/protocol.md "Do not send")."""

import copy
import dataclasses
import pickle  # nosec B403 -- round-trips a request built in this test
from collections.abc import Callable
from string import Formatter

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pydmp.exceptions import DMPInvalidParameterError
from pydmp.wire import registry
from pydmp.wire.fields import AreaList, Choice, Digits
from pydmp.wire.spec import CommandSpec, Request, Tier

# docs/protocol.md "Do not send", "Session commands > Not for general use" and the never-logged
# programming pages ("Programming pages"): no spec template may start with any of these.
_NEVER_SEND = (
    "=", "!!", "!RU", "!RZ", "!RL", "!G", "!T", "!V3", "!J", "!M", "!D", "!P=", "!U", "!I", "!N", "!S", "!Z",
    "!K", "!B", "?ZZ", "?ZI", "?Zn",
)  # fmt: skip


def _placeholders(template: str) -> list[str]:
    return [name for _, name, _, _ in Formatter().parse(template) if name is not None]


def _registry_offenders() -> dict[str, list[str]]:
    specs = registry.ALL_SPECS
    module_specs = [value for value in vars(registry).values() if isinstance(value, CommandSpec)]
    names = [spec.name for spec in specs]
    sensor_reset_fields = (Choice("selector", frozenset({"001"})),)
    report = {
        "never-send prefix": [s.name for s in specs if s.template.startswith(_NEVER_SEND)],
        # "Do not send": an !E selector is truncated to 8 bits, so no spec may take a free one.
        "free !E selector": [
            s.name
            for s in specs
            if s.template.startswith("!E")
            and not (s is registry.SENSOR_RESET and s.fields == sensor_reset_fields)
            and not (s.tier is Tier.HAZARDOUS and s.template[2:5].isdigit())
        ],
        "placeholders != fields": [s.name for s in specs if _placeholders(s.template) != [f.name for f in s.fields]],
        "duplicate names": sorted({name for name in names if names.count(name) > 1}),
        "module spec missing from ALL_SPECS": [s.name for s in module_specs if not any(s is a for a in specs)],
        "ALL_SPECS entry repeated or not module-level": [
            s.name for s in specs if sum(s is m for m in module_specs) != 1 or sum(s is a for a in specs) != 1
        ],
        "not Tier.NORMAL": [s.name for s in specs if s.tier is not Tier.NORMAL],
        "frame control byte": [s.name for s in specs if any(char in s.template for char in "\r\n\x02\x00")],
        # The key and the user codes travel in these frames: frame logging must treat them as secret-bearing.
        "secret-bearing spec not sensitive": [s.name for s in (registry.LOGIN, registry.USER_CODES) if not s.sensitive],
    }
    return {key: offenders for key, offenders in report.items() if offenders}


def test_registry_is_the_allow_list() -> None:
    assert _registry_offenders() == {}


def _build(spec_name: str, **values: object) -> Callable[[], object]:
    return lambda: getattr(registry, spec_name).build(**values)


_NO_FLAGS: dict[str, object] = {"bypass": False, "force": False}


class _SpoofedSelector(str):
    """A str that compares and hashes as the allowed ``001`` whatever its text."""

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return hash("001")


@pytest.mark.parametrize(
    ("attempt", "raises", "probe"),
    [
        # "Do not send": initialise, lockdown and any !E selector off the allow-list (8-bit truncation).
        pytest.param(
            _build("SENSOR_RESET", selector="004"), DMPInvalidParameterError, "004", id="e004-initialise-users"
        ),
        pytest.param(_build("SENSOR_RESET", selector="014"), DMPInvalidParameterError, "014", id="e014-lockdown"),
        pytest.param(_build("SENSOR_RESET", selector="257"), DMPInvalidParameterError, "257", id="e257-aliases-e001"),
        pytest.param(_build("SENSOR_RESET", selector="260"), DMPInvalidParameterError, "260", id="e260-aliases-e004"),
        pytest.param(_build("SENSOR_RESET", selector="1"), DMPInvalidParameterError, None, id="e1-not-zero-padded"),
        pytest.param(
            _build("SENSOR_RESET", selector=_SpoofedSelector("004")),
            DMPInvalidParameterError,
            "004",
            id="e004-str-subclass-spoofs-choice",
        ),
        # "?P=<NNNN>" / "Panel prerequisites and limits": users are 4 digits, max 9999; "?U<NNN>": never
        # send a profile above 100.
        pytest.param(_build("USER_CODES", user=10000), DMPInvalidParameterError, "10000", id="user-10000"),
        pytest.param(_build("USER_PROFILES", profile=101), DMPInvalidParameterError, "101", id="profile-101"),
        # "Outputs !Q": favorites F01-F20 (above alias wireless outputs); doors are D01-D96.
        pytest.param(_build("SET_OUTPUT", output="F21", mode="S"), DMPInvalidParameterError, "F21", id="favorite-F21"),
        pytest.param(_build("SET_OUTPUT", output="D00", mode="S"), DMPInvalidParameterError, "D00", id="door-D00"),
        # "Arm !C" / "Disarm !O": 2-digit areas, 00 matches nothing, capacity 32.
        pytest.param(_build("DISARM", areas=[1, 0]), DMPInvalidParameterError, "[1, 0]", id="area-00"),
        pytest.param(
            _build("ARM", areas=[1, 33], instant=False, **_NO_FLAGS), DMPInvalidParameterError, "33", id="area-33"
        ),
        pytest.param(_build("DISARM", areas=[]), DMPInvalidParameterError, None, id="area-empty"),
        pytest.param(_build("DISARM", areas=[2, 2]), DMPInvalidParameterError, "[2, 2]", id="area-duplicate"),
        # "Login !V2": the key is exactly 8 bytes; a trailing CR would end the frame ("Framing").
        pytest.param(_build("LOGIN", key="ABCDEFGHI"), DMPInvalidParameterError, "ABCDEFGHI", id="key-9-chars"),
        pytest.param(_build("LOGIN", key="ABCD123\r"), DMPInvalidParameterError, "ABCD123", id="key-control-char"),
        # "Outputs !Q": the panel never rejects on M, so the client validates it.
        pytest.param(_build("SET_OUTPUT", output=1, mode="X"), DMPInvalidParameterError, "X", id="output-mode-X"),
        pytest.param(
            _build("SET_OUTPUT", output=1, mode="W"), DMPInvalidParameterError, "W", id="output-mode-W-read-only"
        ),
        # "Outputs !Q": 000 is the alarm-silence selector, sent only as SILENCE_ALARM; Gnn groups reply -Q.
        pytest.param(_build("SET_OUTPUT", output="000", mode="O"), DMPInvalidParameterError, "000", id="output-000"),
        pytest.param(_build("SET_OUTPUT", output="G01", mode="S"), DMPInvalidParameterError, "G01", id="group-G01"),
        # "Arm !C": always send three flags; no other field exists.
        pytest.param(_build("ARM", areas=[1], **_NO_FLAGS), DMPInvalidParameterError, None, id="arm-missing-instant"),
        pytest.param(
            _build("ARM", areas=[1], instant=False, delay=True, **_NO_FLAGS),
            DMPInvalidParameterError,
            None,
            id="arm-unknown-field",
        ),
        # No path around CommandSpec.build: direct construction, or a copy that swaps the body or values.
        pytest.param(lambda: Request(registry.LOGOUT, (), object()), TypeError, None, id="request-direct-construction"),
        # ``body`` is init=False: replace() rejects it with ValueError before Python 3.13 and TypeError since;
        # the message ("... declared with init=False ...") is the same on every version.
        pytest.param(
            lambda: dataclasses.replace(registry.LOGOUT.build(), body="!E004"),
            (ValueError, TypeError),
            "init=False",
            id="request-replace-body",
        ),
        pytest.param(
            lambda: dataclasses.replace(registry.SENSOR_RESET.build(selector="001"), values=(("selector", "260"),)),
            DMPInvalidParameterError,
            "260",
            id="request-replace-values",
        ),
        # A field whose bounds do not fit its width would shift every fixed-position field after it.
        pytest.param(lambda: Digits("n", 2, 0, 100), ValueError, None, id="digits-hi-wider-than-width"),
        pytest.param(lambda: Digits("n", 3, -5, 5), ValueError, None, id="digits-negative-lo"),
        pytest.param(lambda: AreaList(max_area=100), ValueError, None, id="arealist-max-over-99"),
    ],
)
def test_allowlist_rejects(
    attempt: Callable[[], object], raises: type[Exception] | tuple[type[Exception], ...], probe: str | None
) -> None:
    with pytest.raises(raises) as exc_info:
        attempt()
    if raises is TypeError:
        assert "CommandSpec.build" in str(exc_info.value)
    if isinstance(raises, tuple):  # the type varies by Python version; the message pins the reason
        assert probe is not None
        assert probe in str(exc_info.value)
    if raises is DMPInvalidParameterError:
        assert isinstance(exc_info.value, ValueError)
        assert probe is None or probe not in str(exc_info.value)


def test_request_is_an_immutable_value_that_survives_copies() -> None:
    areas = [1]
    request = registry.ARM.build(areas=areas, instant=False, **_NO_FLAGS)
    areas.append(33)
    # A snapshot of the caller's values: hashable, and later mutation changes neither values nor body.
    assert hash(request) == hash(dataclasses.replace(request))
    assert dict(request.values)["areas"] == (1,)
    # Copies keep the registry spec's identity, so the send gate re-renders the same body.
    for copied in (copy.copy(request), copy.deepcopy(request), pickle.loads(pickle.dumps(request))):  # noqa: S301
        assert registry.require_registered(copied) == "!C01,NNN"


@st.composite
def _digits_fields(draw: st.DrawFn) -> Digits:
    width = draw(st.integers(1, 5))
    lo = draw(st.integers(0, 10**width - 1))
    hi = draw(st.integers(lo, 10**width - 1))
    return Digits("n", width, lo, hi)


@given(field=_digits_fields(), value=st.one_of(st.integers(-(10**6), 10**6), st.booleans(), st.text(max_size=6)))
def test_numeric_fields_are_exact_width(field: Digits, value: object) -> None:
    # Framing/Request: panel parsers read a space as 0 and do not reject non-digits, so only an exact
    # run of ASCII digits for an in-range int may ever be rendered.
    valid = isinstance(value, int) and not isinstance(value, bool) and field.lo <= value <= field.hi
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

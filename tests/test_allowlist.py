"""The command allow-list: field validators and registry integrity (docs/protocol.md "Do not send")."""

from string import Formatter

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydmp.wire.spec import CommandSpec, Tier

from pydmp.exceptions import DMPInvalidParameterError
from pydmp.wire import registry
from pydmp.wire.fields import Choice, Digits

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
    module_specs = [
        value for value in vars(registry).values() if isinstance(value, CommandSpec)
    ]
    names = [spec.name for spec in specs]
    sensor_reset_fields = (Choice("selector", frozenset({"001"})),)
    report = {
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
        "not Tier.NORMAL": [s.name for s in specs if s.tier is not Tier.NORMAL],
        "frame control byte": [
            s.name for s in specs if any(char in s.template for char in "\r\n\x02\x00")
        ],
    }
    return {key: offenders for key, offenders in report.items() if offenders}


def test_registry_is_the_allow_list() -> None:
    assert _registry_offenders() == {}


@st.composite
def _digits_fields(draw: st.DrawFn) -> Digits:
    width = draw(st.integers(1, 5))
    lo = draw(st.integers(0, 10**width - 1))
    hi = draw(st.integers(lo, 10**width - 1))
    return Digits("n", width, lo, hi)


@given(
    field=_digits_fields(),
    value=st.one_of(st.integers(-(10**6), 10**6), st.booleans(), st.text(max_size=6)),
)
def test_numeric_fields_are_exact_width(field: Digits, value: object) -> None:
    # Framing/Request: panel parsers read a space as 0 and do not reject non-digits, so only an exact
    # run of ASCII digits for an in-range int may ever be rendered.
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

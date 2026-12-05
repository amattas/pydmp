"""The command allow-list: field validators and registry integrity (docs/protocol.md "Do not send")."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydmp.wire.fields import Digits

from pydmp.exceptions import DMPInvalidParameterError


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

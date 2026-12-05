"""Request encoder and reply frame reader (docs/protocol.md "Framing")."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydmp.wire.framing import FrameReader, encode_request

from pydmp.exceptions import DMPInvalidParameterError, DMPInvalidResponseError


@pytest.mark.parametrize(
    ("account", "body", "expected"),
    [
        pytest.param(
            "1",
            "!H",
            b"@    1!H\r",
            id="Framing/Request: account 1 !H = 40 20 20 20 20 31 21 48 0D",
        ),
        pytest.param(
            "00001", "!H", b"@00001!H\r", id="Framing/Request: 00001 kept as given"
        ),
        pytest.param(
            "123456",
            "!H",
            DMPInvalidParameterError,
            id="Framing/Request: AAAAA is exactly 5 chars",
        ),
        pytest.param("1a", "!H", DMPInvalidParameterError, id="account: digits only"),
        pytest.param("1", "", DMPInvalidParameterError, id="body: empty"),
        pytest.param(
            "1",
            "!V2AB\rCD",
            DMPInvalidParameterError,
            id="Framing/Request: CR ends a frame",
        ),
        pytest.param(
            "1",
            "!V2AB\nCD",
            DMPInvalidParameterError,
            id="Framing/Request: LF is ignored",
        ),
        pytest.param(
            "1",
            "!V2AB\x02CD",
            DMPInvalidParameterError,
            id="Framing/Request: STX discards a partial frame",
        ),
        pytest.param("1", "!V2AB\x00CD", DMPInvalidParameterError, id="body: NUL"),
        pytest.param("1", "!V2ABÄCD", DMPInvalidParameterError, id="body: non-ASCII"),
    ],
)
def test_encode_request(
    account: str, body: str, expected: bytes | type[Exception]
) -> None:
    if isinstance(expected, bytes):
        assert encode_request(account, body) == expected
        return
    with pytest.raises(expected) as exc_info:
        encode_request(account, body)
    # The body may carry the remote key: it is never echoed in the error.
    assert not body or body not in str(exc_info.value)


_VALID = b"\x02@     1+O\r"


@pytest.mark.parametrize(
    ("stream", "expected", "nuls"),
    [
        pytest.param(
            b"\x02@     1*H\r\x00",
            [b"@     1*H"],
            1,
            id="Framing/Reply: CR ends a frame, NUL after it skipped",
        ),
        pytest.param(
            b"\x02@     1*H\r", [b"@     1*H"], 0, id="Framing/Reply: NUL optional"
        ),
        pytest.param(
            b"\x02@   \n  1+O\r\x00",
            [b"@     1+O"],
            1,
            id="Framing/Request: LF ignored",
        ),
        pytest.param(
            b"\r\r\x02@     1--\r",
            [b"@     1--"],
            0,
            id="Framing/Request: CR on empty buffer ignored",
        ),
        pytest.param(
            b"\x02@  junk\x02@     1+C\r",
            [b"@     1+C"],
            0,
            id="Framing/Request: STX discards partial",
        ),
        pytest.param(
            b"\x02@     1+V\r\x00\x02@     1*H\r\x00",
            [b"@     1+V", b"@     1*H"],
            2,
            id="Framing/Reply: two frames, NUL between",
        ),
        pytest.param(
            b"\x02@     1*" + b"X" * 16 + b"\r",
            DMPInvalidResponseError,
            0,
            id="overflow raises and resets",
        ),
    ],
)
def test_frame_reader(
    stream: bytes, expected: list[bytes] | type[Exception], nuls: int
) -> None:
    reader = FrameReader(max_frame=16)
    if isinstance(expected, list):
        assert reader.feed(stream) == expected
    else:
        with pytest.raises(expected):
            reader.feed(stream)
        assert reader.feed(_VALID) == [b"@     1+O"]
    assert reader.nuls_skipped == nuls


_bodies = st.binary(min_size=1, max_size=40).filter(
    lambda b: not set(b) & {0x00, 0x02, 0x0A, 0x0D}
)


@given(
    frames=st.lists(st.tuples(_bodies, st.booleans()), max_size=6),
    cuts=st.lists(st.integers(min_value=0, max_value=400), max_size=10),
)
def test_frame_reader_chunking_property(
    frames: list[tuple[bytes, bool]], cuts: list[int]
) -> None:
    stream = b"".join(
        b"\x02" + body + b"\r" + (b"\x00" if nul else b"") for body, nul in frames
    )
    bounds = sorted({0, len(stream), *(c for c in cuts if c < len(stream))})
    reader = FrameReader()
    got = [
        frame
        for lo, hi in zip(bounds, bounds[1:], strict=False)
        for frame in reader.feed(stream[lo:hi])
    ]
    assert got == [body for body, _ in frames]
    assert reader.nuls_skipped == sum(nul for _, nul in frames)

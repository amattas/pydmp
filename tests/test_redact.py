"""The single log-redaction function (docs/protocol.md: Login, user codes, profiles, programming pages)."""

import pytest
from pydmp.wire.redact import redact


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("@    1!V2ABCD1234\r", "@    1!V2<redacted>\r", id="Login !V2: remote key"),
        pytest.param(
            b"@     1*P=00011A2B3C4D5E6F0A1B2C000000000000010125----YNN000000ALICE\x1e----",
            "@     1*P=<redacted>",
            id="?P= user codes",
        ),
        pytest.param("@     1*U001FF000000FF000000001", "@     1*U<redacted>", id="?U profiles"),
        pytest.param(
            "@     1*ZZ12345678",
            "@     1*ZZ<redacted>",
            id="Programming pages: ?ZZ lockout code",
        ),
        pytest.param(
            "@     1*ZI1C0A80001",
            "@     1*ZI<redacted>",
            id="Programming pages: ?ZI network",
        ),
        pytest.param(
            "@     1*Zn2DEADBEEF",
            "@     1*Zn<redacted>",
            id="Programming pages: ?Zn network",
        ),
        pytest.param(
            b"@     1*WS---N-NN-NN-N-N",
            "@     1*WS---N-NN-NN-N-N",
            id="non-secret frame unchanged",
        ),
        pytest.param(
            b"\x02@     1*P=00011A2B3C\r\x00\x02@     1*H\r",
            "\x02@     1*P=<redacted>\r\x00\x02@     1*H\r",
            id="redaction stops at CR",
        ),
    ],
)
def test_redact(text: str | bytes, expected: str) -> None:
    assert redact(text) == expected

"""The ``?P=`` seed (docs/protocol.md "?P=<NNNN> user codes", Obfuscation).

The keystream and the secret-block transform are pinned by the hard-coded known-answer rows of
``test_decode_user_row`` (one of them has seed 0, which exercises the 0 -> 0xFF rule).
"""

import pytest

from pydmp.crypto import key_term, row_seed


# seed = ((account & 0xFF) + user) ^ h(K0,K1) ^ h(K6,K7) mod 256, K the 8-byte key as sent, n() = index in
# uppercase 0123456789ABCDEF, 0xFF for any other byte, so h(a,b) = ((n(a) << 4) + n(b)) & 0xFF and a pair of
# non-hex bytes gives (0xFF0 + 0xFF) & 0xFF = 0xEF.
@pytest.mark.parametrize(
    ("account", "user", "key", "seed"),
    [
        # (300 & 0xFF) + 300 = 344; h(A,B) ^ h(3,4) = 0xAB ^ 0x34 = 0x9F; (0x158 ^ 0x9F) & 0xFF = 0xC7.
        pytest.param(300, 300, "ABCD1234", 0xC7, id="acct300-user300"),
        # Firmware reading only: short, lowercase and non-hex keys are [bench] (docs/protocol.md open item 5), so
        # a bench result that differs corrects these three rows rather than breaking them.
        # h(a,b) = 0xEF (lowercase is not in the table); 0xEF ^ 0x34 = 0xDB; 2 ^ 0xDB = 0xD9.
        pytest.param(1, 1, "abcd1234", 0xD9, id="lowercase"),
        # "1234" sent space-padded: h(1,2) = 0x12, h(' ',' ') = 0xEF; 0x12 ^ 0xEF = 0xFD; 2 ^ 0xFD = 0xFF.
        pytest.param(1, 1, "1234    ", 0xFF, id="short-key"),
        # h(G,H) = 0xEF, h(9,9) = 0x99; 0xEF ^ 0x99 = 0x76; 2 ^ 0x76 = 0x74.
        pytest.param(1, 1, "GHxxzz99", 0x74, id="non-hex"),
    ],
)
def test_seed_known_answer(account: int, user: int, key: str, seed: int) -> None:
    assert row_seed(account, user, key_term(key)) == seed

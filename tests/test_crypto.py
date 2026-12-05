"""Tests for LFSR encryption."""

import pytest

from pydmp.crypto import DMPCrypto, key_term, row_seed


# docs/protocol.md "?P=<NNNN> user codes", Obfuscation: seed = ((account & 0xFF) + user) ^ h(K0,K1) ^ h(K6,K7)
# mod 256, K the 8-byte key as sent, n() = index in uppercase 0123456789ABCDEF, 0xFF for any other byte, so
# h(a,b) = ((n(a) << 4) + n(b)) & 0xFF and a pair of non-hex bytes gives (0xFF0 + 0xFF) & 0xFF = 0xEF.
@pytest.mark.parametrize(
    ("account", "user", "key", "seed"),
    [
        # (300 & 0xFF) + 300 = 344; h(A,B) ^ h(3,4) = 0xAB ^ 0x34 = 0x9F; (0x158 ^ 0x9F) & 0xFF = 0xC7.
        pytest.param(300, 300, "ABCD1234", 0xC7, id="acct300-user300"),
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


class TestDMPCrypto:
    """Test LFSR encryption."""

    def test_init(self) -> None:
        """Test initialization."""
        crypto = DMPCrypto(123, "ABCD1234")
        assert crypto.account_number == 123
        assert crypto.remote_key == "ABCD1234"

    @pytest.mark.parametrize("account", [0, 100000])
    def test_init_invalid_account(self, account: int) -> None:
        """Test invalid account number."""
        with pytest.raises(ValueError, match="Account number must be between"):
            DMPCrypto(account, "")

    def test_generate_seed(self) -> None:
        """Test seed generation."""
        crypto = DMPCrypto(1, "")
        seed = crypto._generate_seed("1234")
        # Seed should be (1 + 1234) & 0xFF = 1235 & 0xFF = 211
        assert seed == 211

    def test_lfsr_iteration(self) -> None:
        """Test LFSR iteration."""
        crypto = DMPCrypto(1, "")
        crypto._seed = 0xFF  # 255
        result = crypto._perform_lfsr()
        # After LFSR: should shift and XOR bits
        assert result != 255
        assert 0 <= result <= 255

    def test_encrypt_decrypt_symmetric(self) -> None:
        """Test that encryption is symmetric."""
        crypto = DMPCrypto(1, "")
        plaintext = "12340000000000000"
        encrypted = crypto.encrypt_string(plaintext)
        decrypted = crypto.decrypt_string(encrypted)
        # Due to symmetric XOR nature, decrypt(encrypt(x)) = x
        assert len(encrypted) == len(plaintext)
        # Seed resets each time based on first 4 chars
        assert decrypted == plaintext

    def test_encrypt_user_code(self) -> None:
        """Test user code encryption."""
        crypto = DMPCrypto(1, "")
        code = "1234"
        encrypted = crypto.encrypt_user_code(code)
        assert len(encrypted) == 6  # Padded to 6 digits
        assert encrypted != "123400"  # Should be encrypted

    @pytest.mark.parametrize(
        "code",
        [
            "123",  # Too short
            "1234567",  # Too long
            "abcd",  # Not digits
        ],
    )
    def test_encrypt_user_code_invalid(self, code: str) -> None:
        """Test invalid user code."""
        crypto = DMPCrypto(1, "")

        with pytest.raises(ValueError, match="User code must be 4-6 digits"):
            crypto.encrypt_user_code(code)

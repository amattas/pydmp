"""The ``?P=`` row obfuscation (docs/protocol.md "``?P=<NNNN>`` user codes", Obfuscation).

Each user row is reseeded from its clear user number: ``seed = ((account & 0xFF) + user) ^ key_term``, with
the key term derived once from the 8-byte ``!V2`` key. The LFSR keystream starts one step after the seed;
code and PIN bytes travel as hex pairs XOR the keystream and the four profiles as decimal triplets XOR the
keystream. XOR is symmetric, so one transform both obfuscates and deobfuscates. Pure: nothing here logs, and
no message carries a block's text.
"""

from typing import Final

_HEX: Final = "0123456789ABCDEF"
_NOT_HEX: Final = 0xFF
_BYTE: Final = 0xFF
_TRIPLETS: Final = 4
_TRIPLET: Final = 3
_PAIR: Final = 2
_KEY_BYTES: Final = 8


def _nibble(char: str) -> int:
    """The firmware's lookup: the index in uppercase ``0123456789ABCDEF``, ``0xFF`` for any other byte.

    Short, lowercase and non-hex keys are unconfirmed: docs/protocol.md open item 5 **[bench]**.
    """
    index = _HEX.find(char)
    return _NOT_HEX if index < 0 else index


def _pair(high: str, low: str) -> int:
    return ((_nibble(high) << 4) + _nibble(low)) & _BYTE


def key_term(key8: str) -> int:
    """The key's contribution to every row seed: ``h(K0,K1) ^ h(K6,K7)``.

    Args:
        key8: The key exactly as ``!V2`` sends it (8 bytes, space-padded by ``Key8``).

    Lowercase and non-hex bytes count as ``0xFF``; a blank key (8 spaces) gives 0 (short, lowercase and
    non-hex keys: docs/protocol.md open item 5 **[bench]**).

    Returns:
        The key term, 0-255.

    Raises:
        ValueError: If ``key8`` is not 8 characters.
    """
    if len(key8) != _KEY_BYTES:
        raise ValueError("the key must be exactly 8 characters")
    return _pair(key8[0], key8[1]) ^ _pair(key8[6], key8[7])


def key_term_proven(key8: str) -> bool:
    """Whether :func:`key_term` is proven for ``key8``: 8 uppercase hex bytes, no padding.

    Short, lowercase and non-hex keys are docs/protocol.md open item 5 **[bench]**.

    Args:
        key8: The key exactly as ``!V2`` sends it.

    Returns:
        True only when every byte is one of ``0123456789ABCDEF``.
    """
    return len(key8) == _KEY_BYTES and all(char in _HEX for char in key8)


def row_seed(account: int, user_number: int, key_term: int) -> int:
    """The keystream seed of one row.

    Args:
        account: The panel account number.
        user_number: The row's clear user number.
        key_term: :func:`key_term` of the session's key.

    Returns:
        ``((account & 0xFF) + user_number) ^ key_term``, mod 256.
    """
    return (((account & _BYTE) + user_number) ^ key_term) & _BYTE


def keystream(seed: int, count: int) -> bytes:
    """``count`` LFSR bytes, the first one step after ``seed``.

    Args:
        seed: The row seed, 0-255.
        count: Number of bytes.

    Returns:
        The keystream.
    """
    state, out = seed & _BYTE, bytearray()
    for _ in range(count):
        feedback = (state ^ state >> 2 ^ state >> 3 ^ state >> 4) & 1
        state = (state >> 1) | (feedback << 7) or _BYTE
        out.append(state)
    return bytes(out)


def _hex_byte(text: str) -> int:
    if len(text) != _PAIR or not set(text) <= set(_HEX):
        raise ValueError("not an uppercase hex pair")
    return int(text, 16)


def _triplet(text: str) -> int:
    if not (text.isascii() and text.isdigit()) or int(text) > _BYTE:
        raise ValueError("not a decimal byte")
    return int(text)


def xor_secret_block(block: str, seed: int, *, hex_pairs: int) -> str:
    """Apply the row's keystream to its secret block (symmetric: obfuscates and deobfuscates).

    Args:
        block: ``hex_pairs`` uppercase hex pairs (code, then PIN) followed by 4 decimal triplets (profiles).
        seed: The row seed.
        hex_pairs: Number of hex pairs (9, or 8 below firmware 103).

    Returns:
        The transformed block, same shape: hex pairs uppercase, triplets ``%03d``.

    Raises:
        ValueError: If the block has the wrong length, a pair is not uppercase hex or a triplet is not a
            decimal 000-255 (the message never carries the block).
    """
    if len(block) != 2 * hex_pairs + _TRIPLETS * _TRIPLET:
        raise ValueError("secret block of the wrong length")
    stream = keystream(seed, hex_pairs + _TRIPLETS)
    pairs = (_hex_byte(block[2 * i : 2 * i + 2]) ^ stream[i] for i in range(hex_pairs))
    base = 2 * hex_pairs
    triplets = (
        _triplet(block[base + _TRIPLET * i : base + _TRIPLET * (i + 1)]) ^ stream[hex_pairs + i]
        for i in range(_TRIPLETS)
    )
    return "".join(f"{value:02X}" for value in pairs) + "".join(f"{value:03d}" for value in triplets)

"""Independent CRC-16/ARC for the fake panel's Serial 3 frames.

Written from the catalogue definition (poly 0x8005 reflected = 0xA001, init 0, no final XOR), not from
pydmp's own code, and pinned by the catalogue check value, so a CRC bug in the library and one here
cannot cancel out.
"""

from typing import Final

CRC16_ARC_CHECK: Final = 0xBB3D
"""Catalogue check value: ``crc16_arc(b"123456789")``."""

_POLY_REFLECTED: Final = 0xA001


def crc16_arc(data: bytes) -> int:
    """Return the CRC-16/ARC of ``data``.

    Args:
        data: Bytes to checksum.

    Returns:
        The 16-bit CRC; ``0`` for empty input.
    """
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ _POLY_REFLECTED if crc & 1 else crc >> 1
    return crc

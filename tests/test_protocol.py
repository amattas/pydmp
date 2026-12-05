"""Tests for DMP protocol encoding/decoding."""

import pytest
from pydmp.wire.pages._legacy import parse_status

from pydmp.protocol import DMPProtocol
from tests.pages import page_payload


class TestDMPProtocol:
    """Test protocol encoding/decoding."""

    @pytest.mark.parametrize(
        "account,expected",
        [
            ("123", "  123"),
            ("1", "    1"),
            ("12345", "12345"),
        ],
    )
    def test_init(self, account: str, expected: str) -> None:
        """Test initialization and account number padding."""
        protocol = DMPProtocol(account, "KEY")
        assert protocol.account_number == expected
        assert len(protocol.account_number) == 5
        assert protocol.remote_key == "KEY"

    @pytest.mark.parametrize(
        "response,expected",
        [
            # Format: STX @ ACCT ACK CMD \r
            (b"\x02@    1+!Q\r", "ACK"),
            # Format: STX @ ACCT NAK CMD \r
            (b"\x02@    1-!O\r", "NAK"),
        ],
    )
    def test_decode_ack_nak(self, response: bytes, expected: str) -> None:
        """Test ACK/NAK response decoding."""
        protocol = DMPProtocol("1", "")
        result = protocol.decode_response(response)
        assert result == expected

    @pytest.mark.parametrize(
        "body,expected",
        [
            (
                # Zones ?WB area header: A + area(3 digits) + A|D + name
                "*WBA001DMain Floor\x1e-",
                {"areas": {"001": {"state": "D", "name": "Main Floor"}}, "zones": {}},
            ),
            (
                # Format: L[ZZZ][State][Name]
                "*WBL001NFront Door\x1e-",
                {"areas": {}, "zones": {"001": {"state": "N", "name": "Front Door"}}},
            ),
            (
                "*WBL002OLiving Room Window\x1e-",
                {"areas": {}, "zones": {"002": {"state": "O", "name": "Living Room Window"}}},
            ),
            (
                "*WBA001DArea 1\x1eL001NFront\x1eL002OBack\x1e-",
                {
                    "areas": {"001": {"state": "D", "name": "Area 1"}},
                    "zones": {
                        "001": {"state": "N", "name": "Front"},
                        "002": {"state": "O", "name": "Back"},
                    },
                },
            ),
        ],
    )
    def test_decode_status(
        self,
        body: str,
        expected: dict[str, dict[str, dict[str, str]]],
    ) -> None:
        """Test status response decoding for areas and zones."""
        result = parse_status(page_payload(body, "WB"))

        assert len(result.areas) == len(expected["areas"])
        assert len(result.zones) == len(expected["zones"])
        for num, fields in expected["areas"].items():
            assert num in result.areas
            assert result.areas[num].state == fields["state"]
            assert result.areas[num].name == fields["name"]
        for num, fields in expected["zones"].items():
            assert num in result.zones
            assert result.zones[num].state == fields["state"]
            assert result.zones[num].name == fields["name"]

    def test_decode_empty_response(self) -> None:
        """Test empty response."""
        protocol = DMPProtocol("1", "")
        result = protocol.decode_response(b"")
        assert result is None

    def test_decode_auth_response(self) -> None:
        """Test authentication response (typically empty/None)."""
        protocol = DMPProtocol("1", "")
        response = b"\x02@    1!V2\r"
        result = protocol.decode_response(response)
        assert result is None  # Auth doesn't return specific data

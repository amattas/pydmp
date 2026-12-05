"""``*WB`` page decoding (Zones ``?WB``)."""

import pytest

from pydmp.wire.pages._legacy import parse_status
from tests.pages import page_payload


class TestStatusPages:
    """``*WB`` pages through decode_reply and the legacy parser."""

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (
                # Zones ?WB area header: A + area(3 digits) + A|D + name
                "*WBA001DMain Floor\x1e-",
                {"areas": {"001": {"state": "D", "name": "Main Floor"}}, "zones": {}},
            ),
            (
                # Zone record: L + zone(3 digits) + status + name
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

"""Event history: the window value model and the ``?EI`` page split (docs/protocol.md "Get time / event history")."""

import importlib

import pytest

from pydmp.exceptions import DMPInvalidParameterError, DMPInvalidResponseError
from pydmp.wire.layouts import NumberedPage
from pydmp.wire.replies import Data
from tests import history_rows as rows


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        # "-----" = no rows.
        pytest.param("-----", NumberedPage(records=(), last_number=None), id="no-rows"),
        pytest.param("00000" + rows.ALARM, NumberedPage(records=(rows.ALARM,), last_number=0), id="one-row"),
        # Rows are concatenated with no separator and split by each frame's LLL (CR counted, CR stripped).
        pytest.param(
            "00001" + rows.ALARM + rows.ARMED,
            NumberedPage(records=(rows.ALARM, rows.ARMED), last_number=1),
            id="two-rows-split-by-LLL",
        ),
        pytest.param(
            "00001" + rows.ALARM + rows.ARMED + "---",
            NumberedPage(records=(rows.ALARM, rows.ARMED), last_number=1),
            id="rows-then-dash-fill",
        ),
        # An unsplittable remainder is skipped (counted once); the header's index still advances the pager.
        pytest.param(
            "00001" + rows.ALARM + rows.with_lll(rows.ARMED, "0x9"),
            NumberedPage(records=(rows.ALARM,), last_number=1, skipped=1),
            id="bad-LLL-digits",
        ),
        pytest.param(
            "00001" + rows.ALARM + rows.ARMED[:-3],
            NumberedPage(records=(rows.ALARM,), last_number=1, skipped=1),
            id="truncated-last-row",
        ),
        # Untrusted input: a foreign root, rows after "-----" or an index that is not 5 ASCII digits is a desync.
        pytest.param(Data("WA", "-----"), DMPInvalidResponseError, id="foreign-root"),
        pytest.param("-----" + rows.ALARM, DMPInvalidResponseError, id="rows-after-no-rows-index"),
        pytest.param("0000x" + rows.ALARM, DMPInvalidResponseError, id="index-not-5-digits"),
    ],
)
def test_decode_history_page(payload: str | Data, expected: NumberedPage[str] | type[Exception]) -> None:
    history = importlib.import_module("pydmp.wire.pages.history")
    data = payload if isinstance(payload, Data) else Data("EI", payload)
    if isinstance(expected, type):
        with pytest.raises(expected):
            history.decode_history_page(data)
        return
    assert history.decode_history_page(data) == expected


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        # A history row is the Serial 3 header without STX or CRC: acct5 + " /" + min5, then the body.
        pytest.param(
            rows.ALARM,
            (rows.ACCOUNT.encode(), True, 12, 42, rows.ALARM[12:]),
            id="history-row (Get time / event history: acct5 /min5 Z..., no CRC)",
        ),
        # A live frame (STX, CRC4, two spaces) is not a history row.
        pytest.param(
            "\x02F14D  " + rows.ALARM,
            None,
            id="live-frame-rejected (Realtime events: STX <CRC4> SP SP <acct5>)",
        ),
    ],
)
def test_parse_history_row(row: str, expected: tuple[object, ...] | None) -> None:
    frame_module = importlib.import_module("pydmp.events.frame")
    if expected is None:
        with pytest.raises(DMPInvalidResponseError) as caught:
            frame_module.parse_history_row(row)
        assert rows.ACCOUNT.strip() not in str(caught.value)
        return
    frame = frame_module.parse_history_row(row)
    assert (frame.account_field, frame.crc_valid, frame.minutes_ago, frame.length, frame.body) == expected


def test_history_window_bounds() -> None:
    # The newer bound may not exceed the older one (both minutes ago); the 0-65535 range stays on the spec.
    history = importlib.import_module("pydmp.model.history")
    with pytest.raises(DMPInvalidParameterError):
        history.HistoryWindow(older_minutes=5, newer_minutes=6)

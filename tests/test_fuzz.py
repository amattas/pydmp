"""Fuzz-corpus replay and property tests for the parsers that read panel-originated data.

The atheris targets in ``fuzz/`` cover the byte/framing paths; every PR replays their
seed corpus (and any fixed crash inputs) here without the fuzz engine. Each target's
``test_one_input`` raises only the exception types documented for that entry point, so the
replay asserts the same contract the fuzzer enforces. The line parsers are covered by
Hypothesis properties below.
"""

from __future__ import annotations

import contextlib
import functools
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from pydmp.discovery.sddp import MAX_AGE_CAP, MAX_PANELS, PanelTable, panel_from_message, parse_sddp
from pydmp.events.frame import message_from_body, parse_frame
from pydmp.events.model import S3Message
from pydmp.events.parser import parse_s3_message
from pydmp.exceptions import DMPInvalidResponseError
from pydmp.testing.frames import RECORD_END
from pydmp.testing.s3 import s3_frame
from pydmp.wire.pages.scans import decode_wa_page, decode_wb_page

if TYPE_CHECKING:
    from types import ModuleType

FUZZ_DIR = Path(__file__).resolve().parents[1] / "fuzz"
CORPUS_DIR = FUZZ_DIR / "corpus"


@functools.cache
def _load_target(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, FUZZ_DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CORPUS = sorted(p for p in CORPUS_DIR.glob("*/*") if p.is_file())


def test_every_target_has_seeds() -> None:
    targets = {p.stem for p in FUZZ_DIR.glob("fuzz_*.py")}
    assert targets, "no fuzz targets found"
    assert targets == {p.parent.name for p in CORPUS}


@pytest.mark.parametrize("path", CORPUS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_corpus_replay(path: Path) -> None:
    # test_one_input lets only documented exceptions through; anything else fails here.
    _load_target(path.parent.name).test_one_input(path.read_bytes())


# Bias generated text toward the characters these parsers branch on.
_protocol_text = st.text(
    alphabet=st.one_of(
        st.sampled_from(["A", "L", "Z", "t", "z", "a", "u", "e", "0", "9", " ", '"', "\\", RECORD_END, "\r", "-"]),
        st.characters(),
    ),
    max_size=200,
)
_minutes = st.integers(min_value=0, max_value=99999)


@given(z_body=_protocol_text, account=st.text(max_size=8), minutes_ago=_minutes)
@example(z_body="Za\\060\\foo\\bar", account="00001", minutes_ago=0)
def test_message_from_body_properties(z_body: str, account: str, minutes_ago: int) -> None:
    msg = message_from_body(account, z_body, minutes_ago=minutes_ago)
    assert msg.raw == z_body
    assert "\\".join(msg.fields) == z_body
    assert msg.definition == z_body[:2]
    assert msg.account == account.strip()
    assert msg.minutes_ago == minutes_ago
    assert msg.type_code is None or " " not in msg.type_code
    assert msg.type_code is None or any(part.startswith("t ") for part in msg.fields)


@given(
    definition=st.one_of(st.sampled_from(["Za", "Zc", "Zq", "Zs", "Zl", "Zd", "Zu", "Zj", "Zn"]), st.text(max_size=3)),
    type_code=st.one_of(st.none(), st.text(max_size=4)),
    fields=st.lists(_protocol_text, max_size=8),
    minutes_ago=_minutes,
)
def test_parse_s3_message_properties(
    definition: str, type_code: str | None, fields: list[str], minutes_ago: int
) -> None:
    msg = S3Message(
        account="00001",
        definition=definition,
        type_code=type_code,
        fields=fields,
        raw="",
        minutes_ago=minutes_ago,
    )
    evt = parse_s3_message(msg)
    assert evt.fields is fields
    assert evt.type_code == type_code
    assert evt.category is None or evt.category.value == definition
    assert evt.code_enum is None or evt.category is not None
    assert evt.is_replay == (minutes_ago > 0)
    assert all(type(number) in {int, type(None)} for number in (evt.area_number, evt.zone_number, evt.user))


_account_field = st.builds(
    lambda number, zeros: str(number).zfill(5) if zeros else str(number).rjust(5),
    st.integers(min_value=0, max_value=99999),
    st.booleans(),
)


@given(
    noise=st.binary(max_size=300),
    body=st.text(alphabet=st.characters(max_codepoint=0xFF), max_size=200),
    account=_account_field,
    minutes_ago=_minutes,
    sign=st.sampled_from("&/"),
    lower_hex=st.booleans(),
)
@example(
    noise=b"\x02F14D      1 &00000Za\\042\\",
    body="Za\\042\\",
    account="    1",
    minutes_ago=0,
    sign="&",
    lower_hex=False,
)
# A body ending in CR: the CRC covers it; only the line's own terminator is outside the CRC.
@example(noise=b"", body="\r", account="    0", minutes_ago=0, sign="&", lower_hex=False)
def test_parse_frame_properties(
    *, noise: bytes, body: str, account: str, minutes_ago: int, sign: str, lower_hex: bool
) -> None:
    # Realtime events: any bytes parse or raise DMPInvalidResponseError only; a frame built by the
    # independent oracle (testing.s3, its own CRC-16/ARC) verifies and round-trips its header and body.
    with contextlib.suppress(DMPInvalidResponseError):
        parse_frame(noise)
    line = s3_frame(body, account=account, minutes_ago=minutes_ago, sign=sign, lower_hex=lower_hex)
    frame = parse_frame(line[:-1])
    assert frame.crc_valid
    corrupt = s3_frame(body, account=account, minutes_ago=minutes_ago, sign=sign, corrupt_crc=True)
    assert not parse_frame(corrupt[:-1]).crc_valid
    assert (frame.account_field, frame.minutes_ago, frame.body) == (account.encode("ascii"), minutes_ago, body)


# Bias generated pages toward record syntax: kinds, digits, status letters, the terminator and the tails.
_page_text = st.text(
    alphabet=st.one_of(st.sampled_from([*"AL0123YNBDX-", RECORD_END]), st.characters()),
    max_size=200,
)


@given(payload=_page_text)
@example(payload=f"L000N{RECORD_END}A033DX{RECORD_END}33N---X{RECORD_END}-")
def test_scan_page_properties(payload: str) -> None:
    # Zones ?WB / Areas ?WA<aa>: any page text decodes or raises DMPInvalidResponseError only; every record
    # kept is in range (zones 1-999, areas 1-32) and an end page carries no record.
    for decode, high in ((decode_wb_page, 999), (decode_wa_page, 32)):
        try:
            page = decode(payload)
        except DMPInvalidResponseError:
            continue
        assert all(1 <= record.number <= high for record in page.records)
        assert not (page.end and (page.records or page.skipped))


def _announcement(mac: int, max_age: int, noise: str) -> bytes:
    """A DMP announcement from 192.0.2.9 with ``mac`` and ``max_age``, plus one header of biased noise."""
    return (
        "NOTIFY ALIVE SDDP/1.0\r\n"
        'From: "192.0.2.9:1902"\r\n'
        f'Host: "xr150-{mac:012x}"\r\n'
        f"Max-Age: {max_age}\r\n"
        'Type: "dmp:security:XR150"\r\n'
        'Manufacturer: "DMP"\r\n'
        f"X-Noise: {noise}\r\n"
    ).encode("ascii")


# Bias generated datagrams toward SDDP syntax: separators, quotes, line ends, hex digits and the header names.
_sddp_text = st.lists(
    st.one_of(
        st.sampled_from([":", '"', "\r", "\n", "-", *"0123456789abcdefABCDEF"]),
        st.sampled_from(["Host", "From", "Type", "Max-Age", "Manufacturer", "Tran", "NOTIFY ALIVE SDDP/1.0"]),
        st.characters(max_codepoint=0x7F),
    ),
    max_size=60,
).map("".join)
_sddp_datagrams = st.lists(
    st.one_of(
        st.builds(
            _announcement,
            st.integers(min_value=0, max_value=2**48 - 1),
            st.integers(min_value=0, max_value=10**7),
            _sddp_text.filter(lambda text: "\n" not in text),
        ),
        _sddp_text.map(lambda text: text.encode("ascii")),
        st.binary(max_size=600),
    ),
    max_size=200,
)


@given(datagrams=_sddp_datagrams)
# More distinct MACs than the table holds, each with a Max-Age far above the cap.
@example(datagrams=[_announcement(mac, 10**7, "") for mac in range(MAX_PANELS + 1)])
def test_parse_sddp_properties(datagrams: list[bytes]) -> None:
    # Discovery (SDDP): untrusted datagrams never raise; the table stays bounded in size and in time.
    table = PanelTable()
    for datagram in datagrams:
        msg = parse_sddp(datagram)
        panel = None if msg is None else panel_from_message(msg, source="192.0.2.9", seen_at=0.0)
        if panel is not None:
            table.observe(panel)
    assert len(table) <= MAX_PANELS
    table.expire(0.0 + MAX_AGE_CAP)
    assert len(table) == 0

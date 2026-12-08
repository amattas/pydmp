"""Programming-page specs (docs/protocol.md "Programming pages"): read-only, listed by the allow-list.

:mod:`pydmp.wire.registry` imports every spec here into :data:`~pydmp.wire.registry.ALL_SPECS`; a spec is sent
only as a member of it.
"""

from typing import Final

from .fields import Choice, Digits
from .replies import Data
from .spec import CommandSpec

_DATA: Final = frozenset({Data})


def _codes(*codes: str) -> frozenset[str]:
    return frozenset(codes)


# Programming pages (read-only; the page letter is case-sensitive: ?Zi is not the sensitive ?ZI)
ZONE_PROGRAMMING: Final = CommandSpec(
    name="zone_programming",
    template="?ZL{zone}",
    fields=(Digits("zone", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("ZL"),
)
"""``?ZL<NNN>``: one zone's programming row (an unprogrammed zone reads type ``UN``)."""
ZONE_PROGRAMMING_LIST: Final = CommandSpec(
    name="zone_programming_list",
    template="?Zl{start}",
    fields=(Digits("start", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("Zl"),
)
"""``?Zl<NNN>``: programmed zones from ``NNN``, at most 2 per page."""
AREA_PROGRAMMING: Final = CommandSpec(
    name="area_programming",
    template="?Za{start}",
    fields=(Digits("start", 2, 1, 32),),
    expects=_DATA,
    reply_codes=_codes("Za"),
)
"""``?Za<NN>``: programmed areas from ``NN``, at most 6 per page."""
OUTPUT_PROGRAMMING: Final = CommandSpec(
    name="output_programming",
    template="?Zi{start}",
    fields=(Digits("start", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("Zi"),
)
"""``?Zi<NNN>``: outputs from output ``NNN`` (3 digits only; a ``Dnn``/``Fnn`` form is open item 7)."""
DEVICE_PROGRAMMING: Final = CommandSpec(
    name="device_programming",
    template="?ZF{start}",
    fields=(Digits("start", 2, 1, 96),),
    expects=_DATA,
    reply_codes=_codes("ZF"),
)
"""``?ZF<NN>``: devices from ``NN`` (01-96), at most 4 per page."""
OUTPUT_GROUP_PROGRAMMING: Final = CommandSpec(
    name="output_group_programming",
    template="?ZG{start}",
    fields=(Digits("start", 3, 1, 20),),
    expects=_DATA,
    reply_codes=_codes("ZG"),
)
"""``?ZG<NNN>``: output groups from ``NNN`` (001-020), up to a 150-byte page."""
KEY_FOB_PROGRAMMING: Final = CommandSpec(
    name="key_fob_programming",
    template="?ZK{start}",
    fields=(Digits("start", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("ZK"),
)
"""``?ZK<NNN>``: programmed key fobs from ``NNN``, at most 2 per page.

A fob's number is a zone number, so ``NNN`` takes the zone range 1-999 (docs/protocol.md "Programming pages
``?Z…``"); Remote Link places XR150/XR550 key fobs at zones 400-449, and the numbers a panel sends are
**[bench]** (open item 7).
"""
HOLIDAY_PROGRAMMING: Final = CommandSpec(
    name="holiday_programming",
    template="?ZH{half}",
    fields=(Choice("half", frozenset({"1", "2"})),),
    expects=_DATA,
    reply_codes=_codes("ZH1", "ZH2"),
)
"""``?ZH1``/``?ZH2``: holiday slots 1-20 or 21-40 (``?ZH``, not the ``?Zh`` open item)."""
OUTPUT_OPTIONS_PROGRAMMING: Final = CommandSpec(
    name="output_options_programming",
    template="?ZQ",
    fields=(),
    expects=_DATA,
    reply_codes=_codes("ZQ"),
)
"""``?ZQ``: the output options record."""

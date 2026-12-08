"""The tier table in docs/guide/safety.md is generated from the code (``iter_tiered`` and the command registry)."""

import typing
from pathlib import Path
from typing import Final

import pydmp.cli as cli
from pydmp import DMPPanel
from pydmp.safety import TieredMember, iter_tiered
from pydmp.wire.spec import Tier
from tests.safety_support import secret_fields

PAGE: Final = Path(__file__).resolve().parents[2] / "docs" / "guide" / "safety.md"
START: Final = "<!-- tier-table:start -->"
END: Final = "<!-- tier-table:end -->"


def _hazardous_row(member: TieredMember) -> str:
    spec = member.spec
    assert spec is not None
    verb = member.name.replace("_", "-")
    shown_verb = f"`{verb}`" if verb in cli.cli.commands else "none"
    return f"| `{member.name}()` | `{spec.name}` | `{spec.template.partition('{')[0]}` | {shown_verb} |"


def _sensitive_row(member: TieredMember) -> str:
    returned = typing.get_type_hints(getattr(DMPPanel, member.name)).get("return")
    fields = ", ".join(f"`{field}`" for field in secret_fields(returned)) or "none (payload rows only)"
    return f"| `{member.name}()` | {fields} |"


def render_tier_table() -> str:
    """The block between the markers, as the code defines it today."""
    members = list(iter_tiered(DMPPanel))
    hazardous = [_hazardous_row(m) for m in members if m.tier is Tier.HAZARDOUS]
    sensitive = [_sensitive_row(m) for m in members if m.sensitive]
    lines = [
        "**Hazardous** (need `allow_hazardous=True` / `--allow-hazardous`):",
        "",
        "| Method | Command | Wire | CLI verb |",
        "|---|---|---|---|",
        *(hazardous or ["| none in 2.0; `set_clock` arrives in 2.1 | | | |"]),
        "",
        "**Sensitive** (frames logged by root and length only; secrets masked in `repr` and the CLI):",
        "",
        "| Method | Secret fields of the result |",
        "|---|---|",
        *sensitive,
    ]
    return "\n".join(lines)


def test_safety_page_matches_code() -> None:
    text = PAGE.read_text(encoding="utf-8")
    block = text.partition(START)[2].partition(END)[0].strip()
    expected = render_tier_table()
    assert block == expected, f"paste this between the tier-table markers in {PAGE.name}:\n{expected}"

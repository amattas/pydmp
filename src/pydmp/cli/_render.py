"""Console, help-section group and value formatting for the PyDMP CLI."""

from typing import Any

import click
from rich.console import Console

console = Console()


class SectionedGroup(click.Group):
    """Click Group that renders commands in named sections for --help."""

    def __init__(self, *args: Any, sections: list[tuple[str, list[str]]] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sections: list[tuple[str, list[str]]] = sections or []

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        if not self.commands:
            return
        # If sections provided, render in groups
        if self._sections:
            for title, names in self._sections:
                with formatter.section(title):
                    rows: list[tuple[str, str]] = []
                    for name in names:
                        cmd = self.get_command(ctx, name)
                        if cmd is None or cmd.hidden:
                            continue
                        rows.append((name, cmd.get_short_help_str()))
                    if rows:
                        formatter.write_dl(rows)
            # Include any commands not listed explicitly
            other_rows: list[tuple[str, str]] = []
            for name, cmd in sorted(self.commands.items()):
                if any(name in names for _, names in self._sections):
                    continue
                if cmd.hidden:
                    continue
                other_rows.append((name, cmd.get_short_help_str()))
            if other_rows:
                with formatter.section("Other Commands"):
                    formatter.write_dl(other_rows)
            return
        # Fallback to default flat list
        super().format_commands(ctx, formatter)


def _fmt_ddmmyy(value: str | None) -> str:
    """Format DDMMYY into a human-readable date like '31 Jul 2025'.

    Returns empty string for None/invalid/zeros.
    """
    if not value or len(value) != 6 or not value.isdigit() or value == "000000":
        return ""
    dd = int(value[0:2])
    mm = int(value[2:4])
    yy = int(value[4:6])
    # Map YY to year: 00-79 => 2000-2079, 80-99 => 1980-1999
    year = 2000 + yy if yy <= 79 else 1900 + yy
    try:
        import datetime as _dt

        dt = _dt.date(year, mm, dd)
        return dt.strftime("%d %b %Y")
    except Exception:
        return ""

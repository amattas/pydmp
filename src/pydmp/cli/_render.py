"""Output of the PyDMP CLI: help sections, the text/JSON `Reporter` and value formatting."""

import datetime as dt
import json
import logging
from collections.abc import Mapping, Sequence
from typing import ClassVar, Final, NoReturn, Protocol, Self

import click
from rich.console import Console
from rich.table import Table

from ..exceptions import DMPCommandNAKError

console = Console()
_DDMMYY: Final = 6
_LAST_2000S_YEAR: Final = 79  # two-digit years up to here are 20xx, later ones 19xx
_LOG = logging.getLogger(__name__)


class SectionedGroup(click.Group):
    """Click group whose ``--help`` lists commands under the named ``sections`` of a subclass."""

    sections: ClassVar[tuple[tuple[str, tuple[str, ...]], ...]] = ()

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """Write each section, then every visible command no section names under "Other Commands"."""
        if not self.sections:
            super().format_commands(ctx, formatter)
            return
        listed = {name for _, names in self.sections for name in names}
        other = tuple(sorted(name for name in self.commands if name not in listed))
        for title, names in (*self.sections, ("Other Commands", other)):
            rows = self._section_rows(ctx, names)
            if rows:
                with formatter.section(title):
                    formatter.write_dl(rows)

    def _section_rows(self, ctx: click.Context, names: Sequence[str]) -> list[tuple[str, str]]:
        commands = ((name, self.get_command(ctx, name)) for name in names)
        return [(name, cmd.get_short_help_str()) for name, cmd in commands if cmd is not None and not cmd.hidden]


class Redactable(Protocol):
    """A value that carries secrets and can mask them (``UserCode``)."""

    def redacted(self) -> Self:
        """Return a copy whose secrets read ``****``."""
        ...


class Reporter:
    """Renders one command's progress, result and failure as rich text or as one JSON document."""

    def __init__(self, *, as_json: bool, show_secrets: bool = False) -> None:
        """Create a reporter.

        Args:
            as_json: Emit JSON documents instead of text.
            show_secrets: Show user codes and PINs (the global ``--show-secrets``); masked as ``****`` otherwise.
        """
        self.as_json = as_json
        self.show_secrets = show_secrets

    def reveal[V: Redactable](self, value: V) -> V:
        """Return ``value`` as this report may show it, in text and JSON alike.

        Args:
            value: A value carrying secrets.

        Returns:
            ``value`` itself with ``--show-secrets``, else its masked copy.
        """
        return value if self.show_secrets else value.redacted()

    def progress(self, text: str) -> None:
        """Show a progress line (text mode only)."""
        if not self.as_json:
            console.print(text, style="cyan", markup=False)

    def done(self, text: str, payload: Mapping[str, object], *, style: str = "green") -> None:
        """Report success: ``text`` in text mode, ``{"ok": true, **payload}`` in JSON mode."""
        if self.as_json:
            click.echo(json.dumps({"ok": True, **payload}))
        else:
            console.print(text, style=style, markup=False)

    def table(
        self, table: Table, key: str, rows: Sequence[Mapping[str, object]], *, skipped: int | None = None
    ) -> None:
        """Report a listing: ``table`` in text mode, ``{"ok": true, key: rows}`` in JSON mode.

        Args:
            table: The text-mode table.
            key: The JSON key of the rows.
            rows: The records (each a value type's ``to_dict()``).
            skipped: Malformed rows the read dropped: a ``skipped`` JSON key, and a text line when non-zero;
                ``None`` for a listing that does not count them.
        """
        if self.as_json:
            extra = {} if skipped is None else {"skipped": skipped}
            click.echo(json.dumps({"ok": True, key: list(rows), **extra}))
            return
        console.print(table)
        if skipped:
            console.print(f"{table.title}: skipped {skipped} malformed rows", style="yellow", markup=False)

    def details(
        self, title: str, key: str, values: Mapping[str, object], *, text: Mapping[str, str] | None = None
    ) -> None:
        """Report one record: a two-column table in text mode, ``{"ok": true, key: values}`` in JSON mode.

        Args:
            title: The table title.
            key: The JSON key of the record.
            values: The record (a value type's ``to_dict()``).
            text: Display rows for text mode; default ``values`` with each value as ``str``.
        """
        if self.as_json:
            click.echo(json.dumps({"ok": True, key: dict(values)}))
            return
        table = Table(title=title)
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="yellow")
        for field, value in (text or {name: str(value) for name, value in values.items()}).items():
            table.add_row(field, value)
        console.print(table)

    def fail(self, exc: Exception, *, exit_code: int = 1, text: str | None = None) -> NoReturn:
        """Report ``exc`` as the command's failure and exit with ``exit_code``.

        Args:
            exc: The failure; its text is shown, never its traceback (``-d`` logs that). A panel refusal
                (``DMPCommandNAKError``) also reports its token as ``code`` in JSON mode.
            exit_code: The process exit status (``pydmp.cli._runner.exit_code_for``).
            text: The text to report instead of ``str(exc)`` (``pydmp.cli._runner.failure_text``).

        Raises:
            SystemExit: Always, with ``exit_code``.
        """
        message = str(exc) if text is None else text
        if self.as_json:
            payload: dict[str, object] = {"ok": False, "error": message}
            if isinstance(exc, DMPCommandNAKError):
                payload["code"] = str(exc.code)
            click.echo(json.dumps(payload))
        else:
            _LOG.error("CLI command failed: %s", message)
            console.print(f"Error: {message}", style="red", markup=False)
        raise SystemExit(exit_code) from exc


def listing(title: str, *details: str) -> Table:
    """Return an empty listing table: ``Number`` and ``Name`` columns, then one column per detail header."""
    table = Table(title=title)
    table.add_column("Number", style="cyan")
    table.add_column("Name", style="magenta")
    for header in details:
        table.add_column(header, style="yellow")
    return table


def fmt_ddmmyy(value: str | None) -> str:
    """Format a panel ``DDMMYY`` date as ``31 Jul 2025``; empty for a missing, zero or invalid date.

    Two-digit years 00-79 map to 2000-2079 and 80-99 to 1980-1999.
    """
    if not value or len(value) != _DDMMYY or not value.isdigit() or value == "000000":
        return ""
    yy = int(value[4:6])
    year = 2000 + yy if yy <= _LAST_2000S_YEAR else 1900 + yy
    try:
        return dt.date(year, int(value[2:4]), int(value[0:2])).strftime("%d %b %Y")
    except ValueError:
        return ""

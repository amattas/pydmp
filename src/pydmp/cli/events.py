"""Serial 3 event commands of the PyDMP CLI: the realtime listener and the panel's event history."""

import asyncio
import json
from dataclasses import asdict
from typing import Final

import click
from rich.markup import escape

from .. import DMPPanel, DMPStatusServer, HistoryBuffer, HistoryWindow, ParsedEvent
from ._render import Reporter, console
from ._runner import panel_command


def _line(evt: ParsedEvent) -> str:
    """One event as a text line (rich markup); every panel-supplied value is escaped, never read as markup."""
    replay = f" (replay, {evt.minutes_ago} min ago)" if evt.is_replay else ""
    text = escape(f"{evt.type_code} a={evt.area} z={evt.zone} v={evt.device} {evt.system_text or ''}")
    return f"[blue]{escape(str(evt.category))}[/blue] {text}{replay}"


@click.command("listen")
@click.option("--host", "-H", default="127.0.0.1", show_default=True, help="Listen host")
@click.option("--port", "-p", default=5001, show_default=True, type=int, help="Listen port")
@click.option("--duration", "-t", default=0, type=int, help="Seconds to run (0=until Ctrl+C)")
@click.option("--json", "-j", "as_json", is_flag=True, help="Output events as JSON (NDJSON)")
def listen(*, host: str, port: int, duration: int, as_json: bool) -> None:
    """Run the realtime Serial 3 listener and print each acknowledged event."""

    def on_event(evt: ParsedEvent) -> None:
        if as_json:
            click.echo(json.dumps(asdict(evt)))
        else:
            console.print(_line(evt))

    async def run() -> None:
        server = DMPStatusServer(host=host, port=port)
        server.subscribe(on_event)
        await server.start()
        try:
            await (asyncio.sleep(duration) if duration > 0 else asyncio.Event().wait())
        finally:
            await server.stop()

    asyncio.run(run())


@panel_command("event-history")
@click.option("--older", type=int, required=True, help="Older bound of the window, minutes ago (0-65535)")
@click.option("--newer", type=int, default=0, show_default=True, help="Newer bound of the window, minutes ago")
@click.option("--door", is_flag=True, help="Read the door-access buffer instead of the standard one")
async def event_history(panel: DMPPanel, out: Reporter, *, older: int, newer: int, door: bool) -> None:
    """Read past events from the panel's event buffer (?EM, ?EI). Every event is a replay."""
    buffer = HistoryBuffer.DOOR_ACCESS if door else HistoryBuffer.STANDARD
    window = HistoryWindow(older_minutes=older, newer_minutes=newer, buffer=buffer)
    out.progress(f"Reading events from {older} to {newer} minutes ago")
    history = await panel.get_event_history(window)
    if not out.as_json:
        for evt in history.events:
            console.print(_line(evt))
    out.done(
        f"{len(history.events)} of {history.count} events",
        {"count": history.count, "events": [asdict(evt) for evt in history.events]},
    )


COMMANDS: Final[tuple[click.Command, ...]] = (listen, event_history)

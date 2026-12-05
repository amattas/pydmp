"""Realtime Serial 3 event command of the PyDMP CLI."""

import asyncio
import json
from dataclasses import asdict
from typing import Final

import click

from .. import DMPStatusServer, ParsedEvent
from ._render import console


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
            replay = f" (replay, {evt.minutes_ago} min ago)" if evt.is_replay else ""
            console.print(
                f"[blue]{evt.category}[/blue] {evt.type_code} a={evt.area} z={evt.zone} v={evt.device} "
                f"{evt.system_text or ''}{replay}"
            )

    async def run() -> None:
        server = DMPStatusServer(host=host, port=port)
        server.subscribe(on_event)
        await server.start()
        try:
            await (asyncio.sleep(duration) if duration > 0 else asyncio.Event().wait())
        finally:
            await server.stop()

    asyncio.run(run())


COMMANDS: Final[tuple[click.Command, ...]] = (listen,)

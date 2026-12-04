"""Realtime Serial 3 event command of the PyDMP CLI."""

import asyncio
import json
from typing import Any, Final

import click

from ..status_parser import parse_s3_message
from ..status_server import DMPStatusServer
from ._render import console


@click.command("listen", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--host", "-H", default="127.0.0.1", show_default=True, help="Listen host")
@click.option("--port", "-p", default=5001, show_default=True, type=int, help="Listen port")
@click.option("--duration", "-t", default=0, type=int, help="Seconds to run (0=until Ctrl+C)")
@click.option("--json", "-j", "as_json", is_flag=True, help="Output events as JSON (NDJSON)")
def listen(host: str, port: int, duration: int, as_json: bool) -> None:
    """Run realtime S3 status server and print parsed events."""

    async def run() -> None:
        server = DMPStatusServer(host=host, port=port)

        def on_event(msg: Any) -> None:
            evt = parse_s3_message(msg)
            if not as_json:
                console.print(
                    f"[blue]{evt.category}[/blue] {evt.type_code} "
                    f"a={evt.area} z={evt.zone} v={evt.device} "
                    f"{evt.system_text or ''}"
                )
            else:
                from dataclasses import asdict

                # Emit newline-delimited JSON events
                click.echo(json.dumps(asdict(evt)))

        server.register_callback(on_event)
        await server.start()
        if duration > 0:
            await asyncio.sleep(duration)
        else:
            try:
                while True:
                    await asyncio.sleep(3600)
            except KeyboardInterrupt:
                pass
        await server.stop()

    asyncio.run(run())


COMMANDS: Final[tuple[click.Command, ...]] = (listen,)

# Event history

The panel keeps a buffer of past events. `get_event_history()` reads one window of it over the command
connection (`?EM`, then `?EI` pages; [wire protocol](../protocol.md), "Get time / event history") and
returns the same `ParsedEvent` values the [realtime listener](realtime-status.md) produces.

!!! warning "Not yet checked on a panel"
    The `?EI` row split (whether a row's `LLL` length still counts the CR the row no longer carries), the index
    of a window's first row and the rows per page are **[bench]** facts (protocol open item 6). They follow the
    firmware reading until a bench capture confirms them.

## Read a window

```python
from pydmp import DMPPanel, HistoryWindow

panel = DMPPanel()
await panel.connect(host, "1", "ABCD1234")
history = await panel.get_event_history(HistoryWindow(older_minutes=1440))  # the last 24 hours
print(f"{len(history.events)} of {history.count} events")
for event in history.events:
    print(event.minutes_ago, event.category, event.type_code, event.zone_number, event.user_name)
await panel.disconnect()
```

A `HistoryWindow` is bounded in minutes ago:

- `older_minutes`: the older bound (0-65535), required.
- `newer_minutes`: the newer bound (0-65535, default 0, now). It may not exceed `older_minutes`
  (`DMPInvalidParameterError`, before anything is sent); a bound outside 0-65535 raises the same error when
  the request is built.
- `buffer`: `HistoryBuffer.STANDARD` (default) or `HistoryBuffer.DOOR_ACCESS`, the door-access buffer.

## The result

`EventHistory` is frozen:

- `window`: the window that was read.
- `count`: the number of records the panel reported for the window.
- `events`: the events read, in panel order, never more than `count` (rows past it are dropped).
  `len(events) < count` when the panel ended the walk early or rows could not be read; unreadable rows are
  skipped with one WARNING that carries only counts.

Every history event has `is_replay=True`, whatever its age: an event aged `0` minutes is still history,
not live state. Never pass history events to `apply_event()`; keep them for display, logbooks or diagnostics.

## One session per walk

The window lives in the session: the `?EM` request and every `?EI` page run on one connection, under one hold
of the session's history cursor. A clock read (`get_clock()`, also `?EM`, which replaces the window) waits
until the walk ends. If the session expires mid-walk, `DMPSessionExpiredError` is raised and the window is
gone with it; call `get_event_history()` again after reconnecting.

## Cost

Each page is one round trip (with the session's request pacing) and carries a few rows, so a wide window on a
busy panel takes many requests. Narrow the window to bound the walk.

## Synchronous code and the CLI

```python
from pydmp import DMPPanelSync, HistoryBuffer, HistoryWindow

panel = DMPPanelSync()
panel.connect(host, "1", "ABCD1234")
history = panel.get_event_history(HistoryWindow(older_minutes=60, buffer=HistoryBuffer.DOOR_ACCESS))
panel.disconnect()
panel.close()
```

```bash
pydmp event-history --older 1440            # the last 24 hours, standard buffer
pydmp event-history --older 60 --door       # the door-access buffer
pydmp event-history --older 1440 --json     # {"ok": true, "count": N, "events": [...]}
```

# Encryption & User Data

`get_user_codes()` and `get_user_profiles()` read the panel's users (`?P=`) and profiles (`?U`). The user rows
carry each user's code, PIN and profiles obfuscated with a weak keystream; pydmp removes it inside
`get_user_codes()`. The wire details are in the protocol reference,
[User codes and profiles](../protocol.md#user-codes-and-profiles).

```python
users = await panel.get_user_codes()  # list[UserCode], deobfuscated
profiles = await panel.get_user_profiles()  # list[UserProfile]
user = await panel.check_code("1234")  # UserCode | None, from a cache read with get_user_codes()
```

## The obfuscation

It is not encryption: anyone with the account number and the remote key can undo it. pydmp reads user rows
only after its `!V2` login and seeds them from that key.

- Each row is reseeded from its clear user **number** (not the user code):
  `seed = ((account & 0xFF) + user_number) ^ h(K[0],K[1]) ^ h(K[6],K[7])`, modulo 256.
- `K` is the 8-byte `!V2` remote key exactly as sent: a shorter key is padded with spaces. `h(a, b)` combines
  two key bytes as hex digits, where only **uppercase** `0`-`9` and `A`-`F` count; any other byte (lowercase, a
  space, punctuation) reads as `0xFF`. A blank key contributes nothing.
- The keystream is an 8-bit LFSR that starts one step after the seed. 13 bytes are obfuscated per row: 6 code
  bytes and 3 PIN bytes (each sent as 2 hex digits) and the 4 profile numbers (each sent as 3 decimal digits).
  Firmware below 103 sends a 10-digit code, so 12 bytes.

How the seed behaves with short, lowercase and non-hex keys is taken from the panel firmware and is not yet
checked against a real panel **[bench]** (protocol reference, open item 5).

The hazardous `write_user()` and `delete_user()` ([Safety](safety.md#user-and-profile-writes)) write the same
row shape with the same seed and keystream, so the panel reads back what was written. Unused code and PIN digits
are `F` and empty profile slots 255; a delete writes the code and PIN all `F`.

## User codes (`?P=`)

pydmp reads `?P=0000`, then `?P=<last + 1>`, until a page has no row or the last user is 9999. Every reply ends in
`----`, which is fill, not a "more" marker. Each `UserCode` has:

| Field | Meaning |
|---|---|
| `number` | User number (0-9999) |
| `code`, `pin` | Hex digits with the `F` fill removed; `""` when none. Never in `repr()` or the default `to_dict()` |
| `profiles` | Assigned profile numbers, in slot order (empty slots, 255, are dropped) |
| `expiration_date`, `start_date` | 6 digits as the panel sends them; their calendar format is not established |
| `active`, `send_code_to_locks`, `temporary` | `Y`/`N` flags |
| `name` | User name |

The row layout depends on the panel's firmware level (`panel.identity.firmware_level`): `start_date` and
`temporary` appear above level 190, `send_code_to_locks` above 181 and `active` above 171; on older firmware they
are `None`.

## Profiles (`?U`)

pydmp reads `?U000`, then `?U<last + 1>`, up to profile 100. Each `UserProfile` has `number`,
`arm_disarm_areas` and `access_areas` (area numbers decoded from the panel's bit masks), `output_group`,
`menu_options` (four masks), `schedules`, `rearm_delay`, `inactive_audit_days` (above firmware 171, else `None`),
`private_doors` (above 201, else `None`) and `name`. The name starts at a different offset on each of those
firmware ranges; pydmp picks the layout from the panel's level. Which area each mask bit stands for (bit `a-1` =
area `a`) is taken from the panel firmware and not yet checked against a real panel **[bench]** (protocol
reference, open item 5).

## Errors and secrets

- A page the panel rejects (`--`) raises `DMPCommandRejectedError`, a NAK raises `DMPCommandNAKError` and a reply
  for another command raises `DMPInvalidResponseError`; no partial list is returned. `check_code()` raises the
  same errors when it has to read the users.
- A malformed row is skipped; one WARNING per read gives the number skipped. No code, PIN or row text is ever
  logged or put in an exception message.
- `UserCode.to_dict()` leaves out `code` and `pin` unless called with `include_secrets=True`;
  `UserCode.redacted()` returns a copy whose code and PIN read `****`.
- The CLI's `get-users` and `check-code` print codes and PINs as `****` unless `--show-secrets` is given;
  `write-user` reads a new code or PIN only at a hidden prompt.

# Wire protocol reference

How DMP XR-series panels talk to an integrator over TCP/IP: the command protocol pydmp
speaks, the event protocol the panel pushes, and panel discovery. Validated 2026-12-04. It
replaces the earlier `commands.md`, which was derived from a Crestron module and was wrong
about most reply formats.

This page describes the protocol, not pydmp's current behaviour; where the library does not
yet match, the gap is tracked as work to do.

## Sources and confidence

| Code | Source | What it proves |
|------|--------|----------------|
| F | XR150 v213 panel firmware (Binary Ninja analysis and raw flash) | What the panel accepts and emits |
| L | DMP Remote Link 2.21 (Binary Ninja analysis, its built-in section tables) | The vendor client: exact requests, reply parsing, **field names** |
| C4 | Control4 driver | A working client (XR550) |
| CR | Crestron Simpl+ modules v1.4.0 and their help files | A working client (XR500) |
| D | DMP documents (LT-0872, LT-1035, LT-1959, LT-1462, Remote Link help) | Serial 3 / PC Log event stream, panel options |

Tags: **[F]** firmware-proven; **[F+L]** firmware and vendor client agree; **[name: L]**
meaning taken from Remote Link's tables; **[bench]** still needs a real panel. Nothing here
has been bench-tested in this pass.

Scope: firmware evidence is XR150 **v213** (12/17/21); one image serves XR150/XR350/XR550.
Row layouts are gated by the panel's firmware level, so other versions return narrower rows.
The reconstructed C is wrong in places; where it and Binary Ninja disagree, Binary Ninja wins.

## The two protocols

The panel speaks two ASCII protocols, on separate connections:

| | Command protocol | Event protocol (Serial 3 / PC Log) |
|---|---|---|
| Direction | Client connects **to** the panel | Panel connects **out** to a host |
| Default port | 2001, 2011 and 8011 (three listeners, one parser) **[F]** | 8001 on the panel side **[F]**; Remote Link listens on 2001 **[L]** |
| Content | `@acct` requests, `+`/`-`/`*` replies | `Z<letter>\…` events with user, area and zone names |
| Section | [Framing](#framing) onward | [Realtime events](#realtime-events-serial-3-pc-log) |

**On `\xFE … \xFF` framing** (seen in notes derived from the Crestron module, including the
earlier `commands.md`). Neither firmware image and nowhere in
Remote Link emits or parses `0xFE`/`0xFF` as delimiters (Binary Ninja constant and data
scans; Remote Link's TCP reader deletes a leading byte above `0x7F` as "unexpected"). In the
Crestron Control Processor module those bytes are written only to its internal
`TO_AREA_MODULES$` output. What is real in those records is the **content**: user, area and
zone names come from the event protocol, and the panel pads them to exactly 16 characters
when a panel option is set. The Crestron module adds the `FE`/`FF` wrapper, the `A`/`Z`/`O`
record letter and its own digit codes. A capture from a real panel showing `FE`/`FF` on
either connection would overrule this.

## Corrections to the earlier `commands.md`

| Earlier claim | Actual |
|----------------|--------|
| Replies framed `\xFE … \xFF` | Wire reply is `STX @ SP <acct5> <body> CR`. See above |
| Commands are bare `!X…\r` | Every request is `@<acct5>` + command + `CR` |
| `!V2` replies `+V2<key>` / `-V2<key>` | Success `+V0…`/`+V1…`; failure `-VC`/`-VA`/`-VB`/`-VU`. Key never echoed; exact 8-byte compare |
| `!H` replies `+H` / `-H` | `*H` |
| `!E001` replies `+E001` / `-E001` | `+E` (no echo, no failure form) |
| `!C<AA>,<B><F>` (two flags) | Three flags: bypass, force, instant |
| `!C`/`!O`/`!Q`/`!X`/`!Y` reply with `A…`/`Z…` records | Short tokens (`+C`, `-CS…`, `+O`, `+Q`, `+X`, `+Y`). The records are event-protocol data |
| `!O<AA>,` and `!Y<ZZZ>,` comma required | Comma optional on both |
| `?WB<AA>Y001` = area status | Ordinary `*WB` zone page stream. Area status is `?WA<aa>` |
| `?WB` `A<area>` "assigns zones" | `A<aaa><state><name>` is its own record (state `A` armed or `D` disarmed) |
| `?WQ<ooo>` = single output | Stateless pager: `*WQ` + rows + `---` |
| `?WS` = 7 contiguous chars | `*WS` + 14 chars, data at 7 fixed positions |
| `? ` reply `0101XR500` | `* 213 X15012/17/21213 ` |
| `?ZX1` serial "variable length" | Fixed: 12 hex MAC + 8 hex serial |
| `?P=` / `?U` start `P=` / `U`; `----` = more | Start `*P=` / `*U`; `----` is fill on every reply |
| "Home/Sleep/Away commands" | Just `!C` with different area lists |
| Message-type 0-9 / zone-type 0-8 digit tables | Crestron-internal numbering of event letters and type codes |

## Framing

### Request
```
[STX] @ AAAAA <class> <root> [args] CR
```
- `AAAAA`: exactly 5 chars, right-justified account. A space is read as digit 0, so `    1`
  and `00001` are equivalent. Non-digits are not rejected. **[F]** Remote Link sends spaces
  and no STX: account 1, `!H` = `40 20 20 20 20 31 21 48 0D`. **[L]**
- `<class>`: `!` command, `?` query, `=` programming write.
- A leading `STX` (0x02) discards any partial frame; LF is ignored; CR on an empty buffer is
  ignored. **[F]**
- **Send one request at a time and wait for the reply.** Two requests in one TCP read can be
  parsed as a single frame. **[F]**
- Account mismatch or missing `@`: a frame with `V` in the root position gets `-VU`;
  everything else is silently dropped.

### Reply
```
STX @ SP AAAAA <body> CR [NUL]
```
- `AAAAA` is 5 wide, space-padded: account 1 → `02 40 20 20 20 20 20 31 … 0D 00`; account
  12345 → `02 40 20 31 32 33 34 35 … 0D 00`. **[F]**
- A NUL follows the CR on the normal socket path (one alternate path omits it). Treat `0x00`
  between frames as optional. **[F][bench]**
- Body is one of:
  - `*<root><sub>…` data. Unwritten buffer bytes are `-`, so data replies carry a `-` tail
    of fixed, per-command length. Names are trimmed (up to 32 chars) and end in `0x1E`.
  - `+…` / `-…` status token.
  - `*H` keep-alive reply.
  - `--` generic reject: unknown class/root/sub-command, or a handler that produced nothing.
- Remote Link also accepts type chars `%` `#` `$` as `+` `-` `*` with a "panel message
  pending" flag. **[L]**

### Session
- Before login, any non-`V` frame (including `!H`) is answered `+V` on listeners that
  require login. Listeners configured without a login requirement log the first frame in
  implicitly with full rights. **[F]** Which mode port 2011 runs is panel configuration.
  **[bench]**
- A successful `!V2` grants everything: all queries, all `!` commands, **and all `=`
  programming writes**. Session user is 32764 ("remote command"). Rights-failure replies
  (`-C-V`, `-OV`, `-OP`, `-PV`, `-UV`, `-JV`, `-QV`, `-PA`) cannot occur on a `!V2` session.
- Idle timeout 90 s, reloaded by login, `!H`, and any command not answered `--`. On expiry
  the panel sends an unsolicited `+V` and logs the session out; the socket stays open.
  **[F][bench]**
- No command carries a user code on a `!V2` session.
- `?WA`, `?WB` and `?WX` share per-session cursor state. Never run `?WA` or `?WX` in the
  middle of a `?WB` scan.

### Status tokens
66 fixed tokens (F internal flash `0x6ccc0`, 5 bytes each):
`--` `+C` `-CS` `+CF` `+CB` `-CA` `+D` `-D` `+E` `-E` `*H` `+H` `+I` `+J` `-JA` `+M` `-MB` `-MC` `+N` `+O` `-OA` `-OO` `+P` `+Q` `-Q` `+T0` `+RU` `-RU` `+U` `+V` `+VC` `-VA` `-VB` `-VC` `-VD` `-VN` `+V0` `-VR` `-XP` `-VU` `-RC` `-VV` `-OV` `-C-V` `-PV` `-NV` `-PA` `-OP` `+BC` `+BV` `-B` `-JV` `-QV` `-EV` `-UV` `-SF` `+S-` `-CL` `+K` `-Ei` `-Eb` `+Ec` `+Ed` `-Ea` `-Ez` `-RH`

Built inline: `+X` `-XU` `+Y` `-YU` `+EM…` `+EI…` `+E213…`.
Never emitted on the integrator listeners in v213: `+H`, `-H`, `-D`, `-MB`, `-VN`, `-VR`, `-VD`.

Remote Link's error text for each **[L]**:

| Reply | Text |
|-------|------|
| `-CA` | Unable to arm. Invalid area selection. |
| `-CS`, `-CL` | Unable to arm. (+ bad-zone list) |
| `-OA` | Unable to disarm. |
| `-OO` | Command disabled in panel. |
| `-XU`, `-YU` | Unused zone. |
| `-XP` | Unable to bypass priority zone. |
| `-Q` | Unable to send output command. / Unable to silence alarm. |
| `-JA` | Unable to send door access. |
| `-MC` / `-MB` | Printer not enabled. / No room in panel for message. |
| `-VC` `-VU` `-VB` `-VA` | Invalid remote key. / Wrong account information. / Panel busy with other communication. / Receiver not authorized to connect. |

## Session commands

### Login `!V2`
`!V2<KEY8>` — the key is compared as exactly 8 bytes. Right-pad shorter keys with spaces; a
blank key is 8 spaces. No case conversion. **[F+L]**

| Reply | Meaning |
|-------|---------|
| `+V0…` / `+V1…` | Success. Body: `+V`, a flag digit, `2`, the account as 5 zero-padded digits, then one 5-digit number per area (the per-area account numbers) |
| `-VC` | Wrong key (session reset) |
| `-VA` | Listener does not allow login (session reset) |
| `-VB` | Busy, or a session is already logged in. A second `!V2` on a logged-in session gets this |
| `-VU` | Account mismatch |

### Logout `!V0`
Reply `+V`, session reset. Send it before logging in again on the same socket.

### Keep-alive `!H`
Reply `*H`. Reloads the 90 s idle timer. Send every 10–30 s (C4: 10 s). **[F+L]**

### Not for general use
- `!V31<KEY8>`, `!V30<32 hex>`: alternate logins returning a `+V3…` banner, and `!T0`
  ("enable checksum"). All switch the session to **checksum mode**: every later request must
  append `<seq digit><4 uppercase hex>` before CR, where the hex is a mod-255 Fletcher check
  over the command plus the digit (`c=(c+b)%255; s=(s+c)%255; hi=0xFF-((s+c)%255);
  lo=0xFF-((hi+c)%255)`); otherwise the reply is `--`. Optional per-command re-auth tails
  exist only here (`-VV` on failure). **[F+L]**
- `!!S…`: AES-128 wrapper around the same text protocol on the same socket (panel passphrase
  option). 7-byte packet head (seq u16, ack u16, type u8, len u16); key = MD5(16-byte
  constant + passphrase). Passphrase padding and handshake contents are not established.

## Status queries

### Version `? `
`? ` (question mark + space) → `* ` + version(3) + suffix(1) + model(4) + date(8,
`MM/DD/YY`) + data version(3) + 1 char. v213: `* 213 X15012/17/21213 `. Model tokens: `X150`,
`X350`, `X550`. **[F+L]**

### Identity `?ZX1`
→ `*ZX1` + 12 uppercase hex (MAC) + 8 uppercase hex (serial); 24 chars.
C4 sample: `*ZX1000B9402C5A900035FE1`. **[F+L]**

### System status `?WS`
→ `*WS` + exactly 14 chars. Values: `N` (or `R`) normal, `T` trouble, `-` not used. **[F+L]**

| Pos (0-based after `*WS`) | Item |
|-----|------|
| 3 | Telephone line 1 |
| 5 | AC power |
| 6 | Battery |
| 8 | Tamper |
| 9 | Printer |
| 11 | Wireless |
| 13 | Telephone line 2 |

Other positions are always `-`. Positions 3 and 13 read `-` when no dialer path is
programmed; 11 reads `-` when wireless is not enabled.

### Inventory `?WX`
→ `*WX1` + areas(2) + zones(3) + users(4) + count(3) + `000` + count(3). Counts of programmed
objects, not capacity; the last two counts are unlabelled. Slow (scans 10000 user slots);
needs a long timeout. **[F]**

### Areas `?WA<aa>`
`aa` = 2-digit start area (`01`). Stateless; there is **no** bare `?WA` continuation.
→ `*WA` + up to 10 rows + `--`. Row: `<aa><s><f2><f3><f4><name>` + `0x1E`. **[F]**, field
names **[name: L]**:

| Field | Values |
|-------|--------|
| `s` armed status | `N` disarmed; `Y` armed; `B` armed (shown as "Armed"; set when an armed area has a burglary-type zone with a status bit set) |
| `f2` alarm status | `Y` in alarm |
| `f3` schedule status | `Y` in schedule |
| `f4` late status | `Y` late |

Loop: `?WA<last+1>` until the reply is exactly `*WA--`. Lists every enabled area, including
areas with no zones. Use this to enumerate areas and read armed state.

### Zones `?WB`
Seed: `?WB<aa|**><f><zzz>`; continue with bare `?WB`.
- `**` = all areas, else a 2-digit area.
- `f` = `Y` adds a first phase listing all 24-hour-class zones (FI PN EM SV FV AR CO)
  panel-wide, outside any area group. Any other char skips that phase.
- `zzz` = 3-digit start zone. `001` = from the start; `000` or an invalid zone returns an
  empty page.

→ `*WB` + 0..11 records, each ending `0x1E`, + one `-`. **[F+L]**

| Record | Layout |
|--------|--------|
| Area header | `A` + area(3 digits) + `A` armed \| `D` disarmed + name |
| Zone | `L` + zone(3 digits) + status + name |

Zone status, in precedence order: `X` bypassed; else by electrical state: `N` normal (`L`
low battery), `S` short, `O` open (`M` missing); a fourth state writes nothing, leaving `-`.

Rules:
- **The only end-of-list signal is the empty page `*WB-`.** Every page ends in `-`. Pages
  hold at most 11 records and about 144 bytes, so they are often short; a new area starts a
  new page.
- Area headers are emitted lazily before an area's first listed zone, so areas with no
  (non-24-hour) zones never appear. Do not use `?WB` to enumerate areas.
- `?WB<aa>Y001` is the same stream filtered to one area (after the 24-hour phase).

### Outputs `?WQ<sss>`
`sss` = 3-digit output, or `Dnn` (door). Stateless: bare `?WQ` and `?WQ000` return an empty
page. → `*WQ` + 0..11 rows + `---`. Row: `<sss><letter><name>` + `0x1E` (unnamed outputs
give 4-char rows). **[F]**

| Letter | Meaning [name: L] |
|--------|---------|
| `O` | Off (also read back after momentary) |
| `P` | Pulse |
| `S` | Steady |
| `T` | Temporal |
| `W` | Wink |
| `a` / `t` | Panic alarm / panic test (other models) |

Walk order from `001`: 1–6, 450–474, 480–499, 500+, `D01`…, `D17`–`D96`.
Loop: re-send `?WQ<last selector>` and drop the duplicate first row; done when nothing new
comes back. (Remote Link instead requests the next valid output number for the model.)

### Other queries
| Wire | Reply | Notes |
|------|-------|-------|
| `?WR<sss>` | `*WR<sss>` + ≤50 letters + `-` | Output status on XT/XR10-class panels [L] |
| `?WD` | `--` | Unimplemented in v213 |
| `?K` | `*K0` / `*K1` | Flag set by `!K`; meaning unknown |
| `?E012` / `?E013` | `*E012`/`*E013` + 2-char tokens + `--` | Initialized / changed programming sections [name: L]. `?E013` consumes state |

## Control commands

### Arm `!C`
```
!C<AA>[<AA>…],<B><F><I>
```
- Areas: concatenated 2-digit numbers. `00` matches nothing; there is no all-areas form.
- Flags **[F+L]**: Remote Link's bad-zone choice maps Bypass → `YN`, Force → `NY`, Refuse →
  `NN`; `I` is the Instant Arm checkbox. With `YY`, bypass wins. `I` takes effect only when
  the panel option allows it, otherwise it is ignored.
- The comma is required. Two flags are safe (the third byte read is the CR); send all three.

| Reply | Meaning |
|-------|---------|
| `+C` | Armed (also when already armed) |
| `+CB` / `+CF` | Armed with zones bypassed / forced |
| `-CA` | No valid area |
| `-CS` + rows | Refused, nothing armed. Faulted zones follow: up to 5 × (`zzz` + 16-char name), no separators |
| `--` | Refused by a panel status gate (meaning not established) |

Home/Sleep/Away is area selection, valid when System Arming Type = HSA: Home `!C01,…`,
Sleep `!C0102,…`, Away `!C010203,…`. All/Perimeter: Perimeter `!C01`, All `!C0102` (area 1 =
perimeter is inferred **[bench]**). The panel does not check arming type.

### Disarm `!O`
```
!O<AA>[<AA>…][,]
```
Trailing comma optional (Remote Link and CR send it; C4 does not).

| Reply | Meaning |
|-------|---------|
| `+O` | Disarmed |
| `-OA` | No valid area |
| `-OO` | Remote Disarm option is off (checked before areas are parsed) |

### Zone bypass / reset `!X` `!Y`
- `!X<ZZZ>` → `+X`; `-XU` unused zone; `-XP` priority zone.
- `!Y<ZZZ>` → `+Y`; `-YU` unused zone. Trailing comma tolerated; Remote Link sends none.

### Outputs `!Q`
```
!Q<SSS><M>
```
- `SSS`: 3-digit output, `Dnn` door, `Fnn` favorite. (`Gnn` output groups parse but v213
  replies `-Q`.)
- `M`: `O` off, `S` steady, `P` pulse, `M` momentary, `T` temporal. **The panel never
  rejects on `M`** — any letter returns `+Q` — so the client must validate.
- Valid numbers (XR150 v213): 001–006 on-board; 450–474 / 480–499 wireless; 500+ LX-Bus up
  to the configured count; `D01`–`D<n>`, `D17`–`D96` doors; `F01`–`F20` favorites.
- `F` only rewrites the first digit to 4, so `F50`–`F74` and `F80`–`F99` alias wireless
  outputs 450–474 / 480–499. Limit `Fnn` to 01–20.

Replies: `+Q`; `-Q` invalid selector.

**Alarm silence**: `!Q000O` → `+Q` **[F+L]** (`!Q00O` on older 2-digit-output panels).

### Sensor reset `!E001`
→ `+E`. Always succeeds. **[F+L]**

### Door access `!J<NN>`
2-digit door (01..device count, 17–96). → `+J`; `-JA` invalid door. **[F+L]**

**Never send `!J00`.** On a `!V2` session the panel indexes door row −1, writes outside the
table and still replies `+J`. **[F]**

### Keypad message `!M<NN><LL><text>`
- `NN`: keypad 01..n; `00` = printer (v213 replies `-MC`); `S␠` = service.
- `LL`: 2-digit text length (Remote Link sends it; v213 ignores these two bytes).
- Text: upper-case, space-padded to 16 for keypads. `^` + 15 spaces clears the message.

→ `+M`. A keypad number above the device count also replies `+M`, with no effect. **[F+L]**

### Alarm cancel / verify `!BC` `!BV`
`!BC` posts the same disarm message as `!O`, for the panel's alarmed areas; `!BV` posts a
verify event. Both reply `-B` on a `!V2` session: the gate rejects session user 32764.
Usable only on a user-code (`!V30`) session. **[F]**

### Set time `!D`
```
!D hh mm ss MM DD YY w zz      (15 digits, no separators)
```
- `hh`: `01`–`11` AM, `12` midnight, `92` noon, `81`–`91` = 1–11 PM.
- `w`: 1–7, Sunday = 1. `zz`: hour-offset code 00–23 — echo the `zz` from `?EM` for no shift.
- Any other `zz` shifts the written hour by f(`zz`) − f(panel's `zz`), f(x) = x > 11 ? x − 12 : x + 12, rolling
  day, month, year and weekday with it; `!D` never stores `zz`. **[F]**
- Year = 2000 + `YY` (in `!D` and in the `?EM` reply's `MMDDYY`). **[F]**
- Always replies `+D`, even when a non-digit made it a no-op. No range checks. **[F+L]**

### Get time / event history `?EM` `?EI`
1. `?EMS0000000001` → `+EM` + count(5) + `HHMMSS` (24-hour) + `MMDDYY` + `w` + `zz`. With
   this argument the count is 0 and the call is a pure clock read.
2. `?EM<m><UUUUU><LLLLL>` opens a window: `m` = `D` door-access buffer, else `S` standard;
   `U` = older bound and `L` = newer bound, in minutes ago (0–65535). The reply has the same
   layout with the record count. The window lives in the session; page on the same
   connection.
3. `?EI<NNNNN>` from `00000` → `+EI` + 5-digit index of the **last** row sent (`-----` = no
   rows) + rows. Next request = last + 1; stop on `-----` or when the index reaches the count.

Row: 5-char account (space-padded) + ` /` + 5-digit age in minutes + a Serial 3 frame with
its CR stripped (`Z<e>\LLL\…`). Rows are concatenated with no separator and are split using
each frame's `LLL` length field; the exact offset arithmetic differs between the F and L
readings (CR counted or not) **[bench]**. **[F+L]**

## User codes and profiles

### `?P=<NNNN>` user codes
→ `*P=` + 0..2 rows + `----`. Loop `?P=<last+1>` until a reply has no row, or last = 9999.

Row (XR150/350/550 v191+; offsets after `*P=`) **[F]**, names **[name: L]**:

| Off | Len | Field |
|-----|-----|-------|
| 0 | 4 | User number (clear) |
| 4 | 12 | User code, hex, obfuscated; unused digits `F` (10 chars on firmware < 103) |
| 16 | 6 | User PIN, hex, obfuscated |
| 22 | 12 | Profiles 1–4, 3 digits each, obfuscated; 255 = none |
| 34 | 6 | Expiration date |
| 40 | 4 | `----`: the v213 emitter leaves it an untouched pad; the C4 driver reads it as an `HHMM` expire time on v182–190, unconfirmed **[bench]** (open item 5); not decoded |
| 44 | 1 | Active user, Y/N (firmware > 171) |
| 45 | 1 | Send code to locks, Y/N (> 181) |
| 46 | 1 | Temporary user, Y/N (> 190) |
| 47 | 6 | Start date (> 190) |
| 53 | … | User name + `0x1E` |

Older firmware levels drop fields from the end of the fixed part, so the name moves forward
**[F]** (the v213 emitter's level gates):

| Firmware level | Code | PIN | Profiles | Expiration | `----` / expire time | Flags at 44 | Start date | Name |
|---|---|---|---|---|---|---|---|---|
| < 103 | 4/10 | 14/6 | 20/12 | 32/6 | 38/4 | none | none | 42 |
| 103–171 | 4/12 | 16/6 | 22/12 | 34/6 | 40/4 | none | none | 44 |
| 172–181 | 4/12 | 16/6 | 22/12 | 34/6 | 40/4 | active | none | 45 |
| 182–190 | 4/12 | 16/6 | 22/12 | 34/6 | 40/4 | active, send to locks | none | 46 |
| ≥ 191 | 4/12 | 16/6 | 22/12 | 34/6 | 40/4 | active, send to locks, temporary | 47/6 | 53 |

Offset/width pairs; the user number is always 0/4. The expiration and start dates are 3 x
`%02d` in the order the record stores them; their calendar format is not established. Whether
the 4 characters at 40 (38 below 103) carry an expire time on v182–190 is unconfirmed
**[bench]** (open item 5); they are not decoded.

Obfuscation **[F+L]**: 13 keystream bytes per row (6 code bytes, 3 PIN bytes, 4 profile
bytes; 12 below firmware 103, with 5 code bytes), reseeded per row from the row's clear user
number.
- LFSR: `s = (s>>1) | (((s ^ s>>2 ^ s>>3 ^ s>>4) & 1) << 7)`; 0 → 0xFF. The first keystream
  byte is one step after the seed; the seed itself is never used. **[F]**
- Code and PIN bytes are sent as 2 uppercase hex digits of `byte ^ ks`; each profile is sent
  as `%03d` of `(profile & 0xFF) ^ ks`, in the order code, PIN, profiles 1–4. XOR is
  symmetric, so the same keystream decodes. **[F+L]**
- Code and PIN are BCD with unused digits `F`; a code and PIN of all `F` with profiles 255
  is the blank (deleted) record **[L]**.
- Seed = `((account & 0xFF) + user_number) ^ h(K[0],K[1]) ^ h(K[6],K[7])` mod 256. `K` is the
  8-byte `!V2` key as sent (space-padded). `h(a,b) = (n(a)<<4)+n(b)`, with `n()` = index in
  **uppercase** `0123456789ABCDEF` and `0xFF` for any other byte. A blank key contributes 0.
  Short, lowercase and non-hex keys are not bench-checked **[bench]** (open item 5).
- The seed uses the user **number**, not the user code.

### `?U<NNN>` profiles
→ `*U` + 0..2 rows + `----`. Profiles 000–100 (the number is truncated to 8 bits; never send
above 100). Unpopulated profiles are skipped. Loop `?U<last+1>` until no rows or last ≥ 100.
Profile 000 is always populated; a profile 001–100 is populated when its arm/disarm or access
mask, menu byte 1 or 2, menu byte 3 or 4 ignoring bit `0x40`, or its inactive user audit days
is nonzero. The output group, schedules, re-arm delay and private doors do not count. **[F]**

Row (v202+) **[F]**, names **[name: L]**:

| Off | Len | Field |
|-----|-----|-------|
| 0 | 3 | Profile number |
| 3 | 8 | Arm/disarm areas mask (hex, least-significant nibble first, bits reversed within each nibble) |
| 11 | 8 | Access areas mask (same encoding) |
| 19 | 3 | Output group |
| 22 | 8 | Menu options masks 1–4 (2 hex each) |
| 30 | 16 | Schedules 1–8 (2 digits each; `--` = none) |
| 46 | 3 | Re-arm delay |
| 49 | 3 | Inactive user audit days (firmware > 171) |
| 52 | 12 | Private doors 1–4, 3 digits each; `000` = none (the stored value 0x60; a zero door byte is device `001`), `001`–`016` a bus device, a wireless device as `501`, `505`, …, `961` **[F]** (> 201) |
| 64 | … | Profile name + `0x1E` |

Name offset is 64 (firmware > 201), 52 (172–201) or 49 (≤ 171).

Area masks **[F]**: the 32-bit mask is sent as 8 hex digits, least-significant nibble first, each
nibble with its 4 bits reversed. So mask bit `b` is digit `b // 4`, value `0x8 >> (b % 4)`.
Reading bit `a-1` as area `a` (areas 1, 2, 5, 32 → `C8000001`) is not checked against known
programming **[bench]** (open item 5).

Profile 000 is always listed; its record is all zero, so it is sent as `000` + `00000000` x 2 +
`000` + `00000000` + `00` x 8 + `000` + `000` (> 171) + `001001001001` (> 201, a zero door byte is
device 1) + an empty name. **[F]**

### Writes (hazardous)
- `!P=<rows>----` → `+P`. Rows mirror the read row with the same obfuscation. A decoded code
  of `AA AA AA AA AA AA` keeps the existing code. **Delete** = a normal row carrying deleted
  values: code and PIN all `F`, profiles 255, blank name **[L]** (the panel logs it as "code
  deleted"). Up to 6 rows.
- `!U<rows>---` → `+U`. Up to 6 rows. A row that leaves the profile unpopulated (see `?U`) is
  written again with menu byte 3 = `0x40` and every schedule cleared; `?U` then skips it. There
  is no other profile delete. **[F]**
- On a `!V2` session the panel **skips** its duplicate-code and forbidden-code checks, so the
  client must validate. A user number above 9999 hangs the panel's parse loop; a profile
  number above 100 desynchronises it. **[F]**
- Both writes read at most 6 rows and reply `+P`/`+U` after the 6th even without the tail. Each
  row's name is read up to 32 bytes ending at `0x1E`. **[F]**
- `!P=` row fields are parsed in read order: the code (N hex pairs XOR the keystream, N = 6, or 5
  below firmware 103), the PIN (3 pairs), the 4 profile triplets, the expiration date (3 x `%02d`),
  the 4-character pad, then the flags and start date the level has, then the name. **[F]**
- The stored PIN is not always the one sent. With panel feature 6 on, the panel derives it from
  the code (its last BCD digit plus 2, mod 10); with it off, it keeps the sent PIN only if one of
  the user's profiles has menu byte 4 bit 2 set, and otherwise clears it. **[F]** The read-back
  is **[bench]** (open item 9).
- The panel's own checks, run only off a plain `!V2` session: the code decoded as BCD with `F`
  digits skipped must not be 0, 984, 6653, 2313 or 8144, nor belong to another user; otherwise
  `-PA` and the remaining rows are dropped (earlier rows stay written). **[F]**
- `-PV` (no user-code rights) and `-PA` answer `!P=`, `-UV` (no profile rights) answers `!U`;
  none can occur on a `!V2` session (Session). **[F]**
- `!U` stores a schedule cell of `00` as "none" (`0xFF`), so a read-modify-write of a `00`
  cell is not idempotent. **[F]**
- `!U` private doors: `000` is none and `001`–`016` a bus device; any other value goes through
  a wireless mapping whose inverse is not established, so a door above 16 may store another
  device **[F]**. pydmp writes only `000`–`016`; writing a wireless door is **[bench]** (open item 9).
- Profile `000` is made on read as an all-zero record and never taken from storage, so a written
  profile 000 never reads back **[F]**; whether `!U000` stores anything, and where, is not
  established. pydmp writes profiles `001`–`100` **[bench]** (open item 9).
- `!U` on firmware levels up to 181 ORs the stored menu byte 4 bits 3–6 back into the record
  (per-level gates at 111, 113, 180 and 181), so a write cannot clear them. **[F]**
- `!P=` send-code-to-locks (levels above 181) is applied only to users 2–20 and only as `Y`; any
  other user reads `N` whatever was sent, and `N` never clears it. **[F]**
- `!P=` clears the temporary flag (offset 46) when the row's name is empty or the middle 2 digits
  of the expiration date are `00`, so such a row reads back `N` whatever was sent. **[F]** The
  read-back is **[bench]** (open item 9).
- Not established: the blank (unset) encoding of the expiration and start dates, whether a
  deleted user still lists on `?P=`, and whether a schedule or private-door cell's position
  matters (pydmp's models keep only the set cells, so a profile write packs them first)
  **[bench]** (open item 9).

## Programming pages `?Z…`

Read-only queries; reply `*Z<letter>` + rows. The page letter is case-sensitive (`?Zi` is not
`?ZI`). Field order, field ids and names come from Remote Link's per-version section tables for
the XR150/350/550 family **[name: L]**; v213 widths and encodings from firmware **[F]**.

Common rules:
- A row is a fixed part, then the trimmed name and `0x1E`. Remote Link's second layout string
  for these pages (the description, `G`/`c`/`mmn`/`l`) is not part of the read row: on v213 the
  row is the fixed part + name + `0x1E` only. **[F+L]**
- The fixed part depends on the panel's firmware level. Every login (`!V2` included) sets the
  session's protocol level from the panel's own firmware version, and `? ` writes the same value,
  so the rows carry every field of that version; a client cannot select a narrower row. **[F]**
- A position the firmware does not write reads `-` (the reply-buffer fill), and Remote Link
  marks some positions unused (`-` in its layout). Y/N fields and selectors left unwritten for
  a row read `-` too. **[F+L]**
- Normal mode scans from the requested number and lists only programmed rows (a separate
  "unseen" continuation mode exists in the session but is not entered by these requests).
  **[F]**
- After the rows the reply ends in a `-` fill: `--` (`?Za`, `?ZF`), `---` (`?Zl`, `?ZK`). `?ZL`
  has no fill, and `?Zi` ends in `----` (from the finalizer's length arithmetic, inferred).
  `?ZG` reserves a 4-byte tail whose last byte the firmware may overwrite (see `?ZG<NNN>`).
  `?ZH` and `?ZQ` are single fixed records with no fill. **[F]**
- None of these handlers touches the `?WB` zone cursor (session `+0xbc`/`+0xbe`): they keep
  their position in the reply row-family state (`+0x3e`/`+0x40`/`+0x44`, `0x80033fbc`), which
  every request in normal mode resets. They can run between `?WB` pages. **[F]**
- Areas 1–32, zones 1–999, outputs 001–999, devices 01–96, output groups 001–020. **[F]**
  A key fob's number is a zone number (`%03u`): the firmware adds the record index to a key-fob
  base it reads at run time **[F]**, and Remote Link places XR150/XR550 key fobs at zones
  400–449 **[L]**. The numbers a panel sends are **[bench]** (open item 7).
- **Output selector** (3 chars, Remote Link kind 9): the output's visible number as `%03u`,
  then a leading `2` is written `D` (door, `Dnn`), a leading `3` `G` (output group, `Gnn`), and
  a leading `4` with a second digit `0`–`4` `F` (favorite, `Fnn`) (formatter `0x800364e4`).
  `000` is no output. **[F]**
- Ranges of firmware levels below are Remote Link's; L also lists 6xx/7xx tables, a separate
  firmware line not covered here. On that line the session level is not the version: the login
  finalizer subtracts 500 from a version of 600 or more **[F]**, and L's 6xx layouts are their
  own (the `?Zl` one is not this table's row at version − 500), so pydmp's newest-layout
  fallback (with its connect-time WARNING) does not cover a 6xx panel: the programming pages refuse
  levels 600 and up. The firmware proves only v213: one field per page is gated
  at level `> 0xca` (203) by the v213 emitter but at 211 by L (`COMPWIRE` on `?ZL`,
  `FREQ1100T` on `?ZF`). L's boundary is used; levels 203–210 cannot be checked on an XR150.

**Fixed width by firmware level** (name offset = fixed width) **[F+L]**:

| Page | Levels → fixed width |
|---|---|
| `?ZL`/`?Zl` | 1–108: 82; 109–171: 83; 172–180: 85; 181–190: 86; 191–210: 87; 211–212: 88; 213–599: 98 |
| `?Za` | 100–180: 23; 181: 24; 182–190: 24; 191–201: 27; 202–599: 28 (no table below 100) |
| `?Zi` | 1–599: 14 |
| `?ZF` | 1–201: 50; 202–210: 51; 211–599: 52 |
| `?ZG` | 1–599: 27 |
| `?ZK` | 1–599: 78 per record, no name |
| `?ZH` | 100–599: 20 cells of 5, no name (no table below 100) |
| `?ZQ` | 1–113: 59; 114–182: 74; 183–190: 77; 191: 80; 192–599: 83; no name |

v213 firmware gates agree **[F]**: `?Za` 23 base, `> 0xb4` +1, `> 0xbe` +3, `> 0xc9` +1;
`?ZL` 82 base, `> 0x6c` +1, `> 0xab` +2, `> 0xb4` +1, `> 0xbe` +1, `> 0xca` +1, `> 0xd4` +10;
`?ZQ` 59 base, `> 0xaa` +15, `> 0xb6` +3, `> 0xbe` +3, `> 0xbf` +3 (`0x80035e40`). `?ZQ`'s +15
gate is at 171 in v213 but 114 in L; L's boundary is used, and levels 114–170 cannot be
checked on an XR150 **[bench]** (open item 7). `?ZG`, `?ZK` and `?ZH` have no level gate in v213.

Area masks (8 characters) use the `?U` encoding: least-significant nibble first, bits
reversed within each nibble (as in `?U<NNN>` profiles). **[F]** Reading bit `a-1` as area `a`
is not checked against known programming **[bench]** (open item 5).

Field meanings (the `L id` columns below) are not yet checked against known programming on a
panel **[bench]** (open item 7); widths and offsets are **[F+L]**.

**`?ZL<NNN>` one zone / `?Zl<NNN>` list.** The request number is mapped to a dense zone
slot: 1–10 on-board, `k1`–`k4` for each configured keypad-bus device `k` (the panel's
device count, XR150 preset 8), and 500–999 LX-Bus; every other number maps to no slot.
**[F]** `?ZL<NNN>` returns zone `NNN`'s row; an unprogrammed zone reads type `UN`, and a
number with no slot (for example `015`, or `100` on an XR150) returns no row. **[F]**
`?Zl<NNN>` lists programmed zones in slot order from `NNN`'s slot: at most 2 rows, then
`---`; a number with no slot returns no row, so the walk does not re-send `<last+1>` blindly.
**[F]** The next request is the next number that can have a slot: `<last+1>` below 10, from
500, and after `k1`–`k3`; `011` after `010`; `(k+1)1` after `k4` (`021` after `014`). A page
with no row from below 500 continues at `?Zl500` (a keypad decade past the device count has
no slot); a page with no row from 500 on, or last ≥ 999, ends the walk. **[F]** The device
count that bounds the keypad decades is not checked against a panel **[bench]** (open item 7).
Zone type codes **[F]**, names **[name: L]**: `NT` Night, `DY` Day, `EX` Exit, `FI` Fire,
`PN` Panic, `EM` Emergency, `SV` Supervisory, `A1` Auxiliary 1, `A2` Auxiliary 2, `FV` Fire
Verify, `AR` Arming, `CO` Carbon Monoxide, `IN` Instant, `DB` Doorbell; `--` Blank; `UN`
unused. This is the only source of zone **type** on the command port.

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 3 | Zone number (`NUMBER`) | `%03u` | all |
| 3 | 2 | Type (`TYPE`) | type code | all |
| 5 | 2 | Area (`AREA_LIST`) | `%02u`; `AR` zones always `01` [F] | all |
| 7 | 1 | Swinger bypass (`SWGR_BYPS`) | Y/N | all |
| 8 | 8 | Prewarn keypads (`PREWARN`) | 8-char mask | all |
| 16 | 1 | Retard (`RETARD`) | Y/N | all |
| 17 | 1 | Fire panel slave (`FACPSLAVE`) | Y/N | all |
| 18 | 1 | Priority zone (`PRIOR_ZN`) | Y/N | all |
| 19 | 8 | Armed areas (`ARMD_AREAS`) | area mask; written for `AR` zones only, else `-` [F] | all |
| 27 | 1 | Wireless (`WIRELESS`) | Y/N; written for zones above 137 only, else `-` [F] | all |
| 28 | 2 | Report with account for area (`RPTAREAACC`) | `%02u` | all |
| 30 | 5 | Disarmed open: message, output(3), output action (`DO_ACT_MSG`, `DO_OUT_NUM`, `DO_OUT_ACT`) | message `-`/`A`/`T`; output selector; action letter | all |
| 35 | 5 | Disarmed short (`DS_ACT_MSG`, `DS_OUT_NUM`, `DS_OUT_ACT`) | same | all |
| 40 | 5 | Armed open (`AO_ACT_MSG`, `AO_OUT_NUM`, `AO_OUT_ACT`) | same | all |
| 45 | 5 | Armed short (`AS_ACT_MSG`, `AS_OUT_NUM`, `AS_OUT_ACT`) | same | all |
| 50 | 1 | Entry delay number (`ENT_DLY`) | digit | all |
| 51 | 1 | Fast response (`FST_RESPNS`) | Y/N | all |
| 52 | 1 | unused (v213 writes `1`) | | all |
| 53 | 1 | Cross zone (`CROSS_ZN`) | Y/N | all |
| 54 | 1 | Check-in time (`WL_CHK_IN`) | list letter | all |
| 55 | 1 | Internal contact (`INTRNL_CON`) | Y/N | all |
| 56 | 1 | End-of-line resistor (`EOL_RES`) | Y/N | all |
| 57 | 1 | Normally open (`NORM_OPN`) | Y/N | all |
| 58 | 8 | Wireless serial number (`SERIAL_NO`) | 8 decimal digits [F] | all |
| 66 | 1 | Contact (`CONTACT_NO`) | digit | all |
| 67 | 1 | Supervision time (`SUPV_TM_SE`) | digit | all |
| 68 | 1 | LED enabled (`WL_LED_EN`) | Y/N | all |
| 69 | 1 | Normally open, wireless (`WL_CON_NO`) | Y/N | all |
| 70 | 1 | Disarm disable (`WL_DIS_DIS`) | Y/N | all |
| 71 | 1 | PIR pulse count (`WL_PULSE`) | `2`/`4` | all |
| 72 | 1 | PIR sensitivity (`WL_SENSE`) | `L`/`H` | all |
| 73 | 1 | Real-time status (`RT_STAT`) | Y/N | all |
| 74 | 3 | unused | | all |
| 77 | 2 | Follow area (`FOLOW_AREA`) | `%02u` | all |
| 79 | 3 | Zone audit days (`ZN_ACT_DYS`) | `%03u` | all |
| 82 | 1 | Traffic count (`TRAFFIC_CT`) | Y/N | ≥ 109 |
| 83 | 1 | Chime sound (`CHIME_SND`) | digit | ≥ 172 |
| 84 | 1 | PIR pet immunity (`WL_PET_IMM`) | `F`/`N` | ≥ 172 |
| 85 | 1 | Lockdown (`LOCKDOWN`) | Y/N, panic zones only | ≥ 181 |
| 86 | 1 | unused | | ≥ 191 |
| 87 | 1 | Competitor wireless (`COMPWIRE`) | Y/N | ≥ 211 (F: ≥ 203) |
| 88 | 10 | Expander serial number (`EXP_SN`) | 10 decimal digits | ≥ 213 |

**`?Za<NN>` area information.** Lists programmed areas from `NN`: at most 6 rows, then `--`;
loop `?Za<last+1>` until a page has no row or last ≥ 32. **[F]**

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 2 | Area number (`NUMBER`) | `%02u` | all |
| 2 | 5 | Account number (`ACCT_NUM`) | `%05u` | all |
| 7 | 1 | Auto arming (`AUTO_ARM`) | Y/N | all |
| 8 | 1 | Bad zones (`BAD_ZN`) | `B` bypass, `F` force arm, `R` refuse arm [F+L] | all |
| 9 | 1 | Auto disarm (`AUTO_DISRM`) | Y/N | all |
| 10 | 3 | Armed output (`STATUS_OUT`) | output selector | all |
| 13 | 1 | Bank safe and vault (`BNK_SF_VLT`) | Y/N | all |
| 14 | 1 | Common area (`COMN_AREA`) | Y/N | all |
| 15 | 1 | Two man rule (`TWO_MAN`) | Y/N | < 182 |
| 15 | 1 | Dual authority (`DUAL_AUTH`) | `N` No, `R` Arm, `D` Disarm, `A` All [F+L] | ≥ 182 |
| 16 | 1 | Arm first (`ARM_FIRST`) | Y/N | all |
| 17 | 3 | Late output (`LATE_OUT`) | output selector | all |
| 20 | 3 | Late/arm delay (`LATEARMDLY`) | `%03u` | all |
| 23 | 1 | Open/close reports (`OP_CL_RPT`) | Y/N | ≥ 181 |
| 24 | 3 | Burglary bell output (`BURG_OUT`) | output selector | ≥ 191 |
| 27 | 1 | Card + PIN (`CARD_PIN`) | Y/N | ≥ 202 |

**`?Zi<NNN>` outputs.** `NNN` is a 3-digit output number. Rows run from that output in the
panel's output order, each keyed by its 3-digit number; there is no fixed row count, the page
is cut at a 150-byte budget, and a request whose number is not a listed output returns no row.
Loop: re-send `?Zi<last number>` (that row comes back first; drop it) until a page brings
nothing new. The last number is the page's final row's, malformed or not; a final row without
a 3-digit number cannot be re-sent, so the walk ends there. The walk, its termination and its namespace are **inferred, medium confidence** from the v213
finalizer **[F]**; the termination (page cut, fill length) and whether `?Zi` accepts a `Dnn`/`Fnn`
selector are open item 7 **[bench]**.

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 3 | Output number (`NUMBER`) | `%03u` | all |
| 3 | 8 | Serial number (`SERIAL_NUM`) | 8 decimal digits for wireless rows; others unwritten | all |
| 11 | 1 | Supervision time (`OUT_SUPV`) | digit | all |
| 12 | 1 | Real-time status (`RT_STAT`) | Y/N | all |
| 13 | 1 | Trip with panel bell (`TRIPWBELL`) | Y/N | all |

**`?ZF<NN>` device setup.** Devices 1 to the panel's device count (XR150 preset 8; at most
16) are one dense range, and devices 17–96 a separate table. **[F]** A page lists devices
from `NN`: at most 4 rows, then `--`. From inside the dense range a page stops at its last
device and continues into 17–96 only when the device count is 16; a request past the dense
range below 17 gets the short `--` reply (no row); 17–96 is reached only by a request of 17
or more. **[F]** Walk: `?ZF01`, then `?ZF<last+1>`; once the dense range ends (a page with no
row, or the short reply), continue at `?ZF17`; a page with no row from 17 on, or last ≥ 96,
ends the walk. **[F]** Whether the short reply reads `*ZF--` or a bare `--` (the generic
reject) is **[bench]** (open item 7); pydmp treats both as the end of the dense range, but only
for a request after `?ZF01` below 17. A firmware feature flag can redirect the exhausted dense
range to 17 within one page; the walk handles both. **[F]** (Remote Link's "max partitions"
use of `?ZF01` applies only to another panel family.)

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 2 | Device number (`NUMBER`) | `%02u` | all |
| 2 | 1 | Device type (`TYPE`) | digit | all |
| 3 | 1 | Fire exit (`FIRE_EXIT`) | Y/N | all |
| 4 | 1 | Public door (`PUBLIC_DR`) | Y/N | all |
| 5 | 8 | Access areas (`ACC_AREAS`) | area mask | all |
| 13 | 8 | Egress areas (`EGR_AREAS`) | area mask | all |
| 21 | 3 | Strike time (`STRK_TIME`) | `%03u` | all |
| 24 | 1 | Output group (`OUTPUT_GRP`) | Y/N | all |
| 25 | 1 | Override (`OVERRIDE`) | Y/N | all |
| 26 | 1 | Auto force arm (`AUTO_FORCE`) | Y/N | all |
| 27 | 8 | Display areas (`DISP_AREAS`) | area mask | all |
| 35 | 1 | Strike delay (`STRIKE_DLY`) | 1 hex digit | all |
| 36 | 1 | Door real-time status (`DOOR_RTS`) | Y/N | all |
| 37 | 1 | Send door forced message (`DOOR_FORCE`) | Y/N | all |
| 38 | 1 | Program 734 options (`PRG_734`) | Y/N | all |
| 39 | 1 | unused | | all |
| 40 | 8 | Serial number (`SERIAL_NUM`) | 8 digits | all |
| 48 | 1 | Supervision time (`SUPV_TIME`) | digit | all |
| 49 | 1 | Device communication type (`COMM_TYPE`) | letter (`K` AX bus, …) | all |
| 50 | 1 | Private door (`PRIVATE_DR`) | Y/N | ≥ 202 |
| 51 | 1 | 1100T frequency (`FREQ1100T`) | digit | ≥ 211 (F: ≥ 203) |

**`?ZG<NNN>` output groups.** Lists groups from `NNN` (001–020) in number order, skipping a
group whose eight outputs are all `000`; there is no fixed row count, the page is cut at a
150-byte budget, then a 4-byte tail. Loop `?ZG<last+1>` until a page has no row or last ≥ 20.
Handler `0x80032098`. **[F]** The handler reserves the tail's 4 bytes at the start and never
writes `-` there; it formats every examined group's eight outputs at the insertion point + 3
before deciding to list the group, so when the last group examined is not listed (all `000`,
or cut by the budget) the tail's 4th byte is that group's first output character: `---0`, not
`----`. **[F]** The exact tail on a panel is **[bench]** (open item 7). Remote Link layout `aaacccdddeeefffggghhhiiijjjb` (all levels). **[F+L]**

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 3 | Output group number (`NUMBER`) | `%03u` | all |
| 3 | 3 | 1st output (`OUT_NUM1`) | output selector; `000` none | all |
| 6–24 | 3 each | 2nd–8th outputs (`OUT_NUM2`–`OUT_NUM8`) | same | all |
| 27 | … | Group name (`NAME`) + `0x1E` | | all |

**`?ZK<NNN>` key fobs.** Lists programmed key fobs from `NNN`: at most 2 records, then `---`;
loop `?ZK<last+1>` until a page has no record. A record is exactly 78 characters with no name
and no `0x1E`; the next record follows at once. Its number is the panel's key-fob base plus the
record index (a zone number; see the common rules), and a request at or below the base starts
at the first fob. Handler
`0x800342a8`. **[F]** Remote Link layout
`aaaUUUUUPPPPPPPPRcAAEEEEEEEEWIIIMDDHHHHHHHHZLLLQBBFFFFFFFFXJJJNCCGGGGGGGGYKKKO` (all levels).
**[F+L]**

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 3 | Key fob number (`NUMBER`) | `%03u` | all |
| 3 | 5 | User number (`USER_NUM`) | `%05u`; `32000` = no user [name: L] | all |
| 8 | 8 | Serial number (`KF_SERIAL`) | 8 decimal digits; `00000000` = none [name: L] | all |
| 16 | 1 | Supervision time (`SUP_TIME`) | digit (list code; `0` none) | all |
| 17 | 1 | Number of buttons (`BUTTONS`) | digit, `1`/`2`/`4` [name: L] | all |
| 18 | 15 | Top button (`ACTION_B1`, `AREAS_B1`, `PRESS_TM1`, `OUTPUT_B1`, `OUT_ACT_B1`) | button | all |
| 33 | 15 | Bottom button (`ACTION_B4`, `AREAS_B4`, `PRESS_TM4`, `OUTPUT_B4`, `OUT_ACT_B4`) | button | all |
| 48 | 15 | Left button (`ACTION_B2`, `AREAS_B2`, `PRESS_TM2`, `OUTPUT_B2`, `OUT_ACT_B2`) | button | all |
| 63 | 15 | Right button (`ACTION_B3`, `AREAS_B3`, `PRESS_TM3`, `OUTPUT_B3`, `OUT_ACT_B3`) | button | all |

Each button, in wire order **[F]**, names **[name: L]**:

| Off | Len | Field | Encoding |
|---|---|---|---|
| +0 | 2 | Action | `%02u` list code: `00` unused, `01` arming, `02` disarming, `03` toggle arm/disarm, `04` status, `05` panic, `06` panic 2 button, others per Remote Link's list |
| +2 | 8 | Areas | area mask (the `?U` encoding, formatter `0x80031060`) |
| +10 | 1 | Press time | `0` short, `1` long |
| +11 | 3 | Output | output selector; `000` none |
| +14 | 1 | Output action | letter from `OPSMFT` (`0x80036228`); L names `O` off, `P` pulse, `S` steady, `M` momentary, `T` toggle |

**`?ZH1` / `?ZH2` holidays.** Exactly `*ZH1` or `*ZH2` (the request's variant echoed; any
variant other than `1` reads the second half) + 20 cells of 5 characters, no fill: `?ZH1` holds
holiday slots 1–20, `?ZH2` slots 21–40. Handler `0x80032458`. **[F]** Remote Link layout `bcccc`
with `FIXED_REPEAT 40`, `SPLIT 100,100`, `EMPTY_STRING "A0000"` (levels 100–999). **[F+L]**

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 1 | Class (`CLASS`) | `A` + class index; Remote Link offers `A`, `B`, `C` | ≥ 100 |
| 1 | 2 | Day of month (`DATE`) | `%02u` | ≥ 100 |
| 3 | 2 | Month (`DATE`) | `%02u`, 1–12 | ≥ 100 |

A cell is a 16-bit word: day in the high byte, class in bits 4–7, month in bits 0–3. The
schedule check `0x8009cb58` matches the high byte against the RTC day of month (`0x4002402c`)
and the low nibble against the RTC month (`0x40024038`), so the order is day, then month. A date
of `0000` (`A0000`) is an empty slot. **[F]**

**`?ZQ` output options.** One fixed record, no name, no fill: `*ZQ` + the fixed part. Handler
`0x80035e40`. **[F]** Remote Link layouts **[F+L]**, by level: 1–113
`ddeefffhhhiiirrrkkklllmmmnnnooopppqqqIIIJJJKKKLLLMMMNNNOOPP`; 114–182 the same +
`------SSSTTTUUU`; 183–190 + `sssRRRSSSTTTUUUVVV`; 191 + `sssRRRSSSTTTUUUVVVWWW`; 192–599 +
`sssRRRSSSTTTUUUVVVWWWXXX`.

| Off | Len | Field (L id) | Encoding | Levels |
|---|---|---|---|---|
| 0 | 2 | Cutoff outputs (`CUTOFF_OUT`) | 2 hex: output `n` (1–6) is mask bit `n-1`, digit `(n-1) // 4`, value `0x8 >> ((n-1) % 4)` (the `?U` digit rule) [F] | all |
| 2 | 2 | Cutoff time, minutes (`CUTOFF_TIM`) | `%02u` | all |
| 4 | 3 | Communication fail output (`COMM_FAIL`) | output selector | all |
| 7 | 3 | Fire alarm output (`FIRE`) | same | all |
| 10 | 3 | Fire trouble output (`FIRE_TRBL`) | same | all |
| 13 | 3 | Ambush output (`AMBUSH`) | same | all |
| 16 | 3 | Entry output (`ENT_DLY`) | same | all |
| 19 | 3 | Exit output (`EXIT_DLY`) | same | all |
| 22 | 3 | Ready output (`READY`) | same | all |
| 25 | 3 | Phone trouble output (`PHN_TRBL`) | same | all |
| 28 | 3 | Late to close output (`LATE_CLOSE`) | same | all |
| 31 | 3 | Device fail output (`DEV_MISS`) | same | all |
| 34 | 3 | Sensor reset output (`SNSR_RESET`) | same | all |
| 37 | 3 | Panic alarm output (`PANIC_OUT`) | same | all |
| 40 | 3 | Closing wait output (`CLS_WT_OUT`) | same | all |
| 43 | 3 | Arm-alarm output (`ARM_ALMOUT`) | same | all |
| 46 | 3 | Supervisory alarm output (`SU_ALM_OUT`) | same | all |
| 49 | 3 | End exit output (`END_EXIT`) | same | all |
| 52 | 3 | Disarmed output (`DISARM_OUT`) | same | all |
| 55 | 2 | Heat saver temperature (`HEAT_SAVER`) | `%02u`; `00` off | all |
| 57 | 2 | Cool saver temperature (`COOL_SAVER`) | `%02u`; `00` off | all |
| 59 | 3 | Burglary output (`BURGLARY`) | output selector; never written by v213 (reads `---`) [F] | ≥ 183 |
| 62 | 3 | AC fail output (`AC_FAIL`) | same, never written by v213 [F] | ≥ 183 |
| 65 | 3 | Home/Perimeter output (`HM_PER_OUT`) | output selector | ≥ 114 |
| 68 | 3 | All/Away output (`ALL_AW_OUT`) | same | ≥ 114 |
| 71 | 3 | Sleep output (`SLEEP_OUT`) | same | ≥ 114 |
| 74 | 3 | Carbon monoxide output (`CO_OUT`) | same | ≥ 183 |
| 77 | 3 | Lockdown output (`LOCKDN_OUT`) | same | ≥ 191 |
| 80 | 3 | Zone monitor output (`ZONEMN_OUT`) | same | ≥ 192 |

Offsets 59–73 are one 15-character block in v213: 59–64 are never written, and what fills
65–73 depends on a panel mode byte (`0xa00227b8` + 0x12): modes 2 and 3 write three outputs,
mode 1 writes only 65 and 68 (from other record fields), and any other mode leaves the block
`-`. **[F]** Which arming mode each value is, and so which of Remote Link's paired names
(home or perimeter, all or away) applies, is not established; the fields are output selectors
under Remote Link's names.

Others, existence confirmed, layouts partly decoded: `?Zr<NN>` schedules, `?ZY1` feature
flags, `?Zw` `?Zs` `?ZP` `?ZV` Z-Wave.

Sensitive — never log: `?ZZ` (programmer lockout code, plaintext), `?ZI1`/`?ZI2`/`?Zn`/`?Zn2`
(network settings; key material in hex, or AES decryptable with the remote key).

## Do not send

A `!V2` session can execute all of these. A library must not emit them without an explicit,
per-command opt-in:

- **Any `=` command** (`=Z…`, `=A…`, `=C…`): programming writes, including the remote key
  (`=ZI`), lockout code (`=ZZ`), network (`=Zn`), feature keys (`=ZY…`), MAC/serial (`=ZX1`),
  boot erase (`=ZXE`).
- `!E004` users (and profiles), `!E005` schedules, `!E006` zones, `!E007` areas: initialize
  **[F+L]**. Destructive. Remote Link also sends `!E00<d>G` and, on one model, `!E000`
  (harmless `-E` on v213, destructive elsewhere).
- `!E014` lockdown; `!E009<p><uuuu>` forgive user; `!E010` (changes reply layouts and re-auth
  requirements); `!E011`; `!E015`–`!E023`; `!E008`.
  - `!E014` → `+E` success, `-E` failure; `-EV` without the session privilege bit; `-VV` only
    after `!E010` announced a protocol level above 200 (never sent). Remote Link names it
    LOCKDOWN and sends exactly `!E014` to one panel family (internal family `0x21`; for the
    others it turns public doors off with `!QD<nn>O`) **[L]**. The firmware reads it as
    a privileged runtime reset whose effect is not established **[F]**; its effect needs a
    capture **[bench]** (open item 10).
  - `!E009<p><uuuu>` → `+E` (forgiven): v213's handler emits only `+E` **[F]**; `-E` is Remote
    Link's failure text for it **[L]**. Remote Link (FORGIVE_USER) sends `!E009` + the
    partition as unpadded decimal + the user as 4 digits **[L]**; v213 ignores byte `<p>` and reads
    the 4 digits after it, so a one-digit partition lines up **[F]**. User `0000` clears every
    user (all 10000 entries). The firmware reads it as clearing a volatile per-user runtime
    word, not the stored user record **[F]**; its effect needs a capture **[bench]** (open item 10).
- **Any `!E` selector not on an allow-list.** The selector is parsed without digit validation
  and truncated to 8 bits: `!E257` runs `!E001`, `!E260` runs `!E004`.
- `!J00` (out-of-bounds write).
- `!RU` (firmware update), `!RZ…` (Z-Wave table transfer), `!RL…`, `!G0`–`!G3` (factory
  test), `!T0` (switches framing).
- `!P=`, `!U`, `!I`, `!Na`/`!Ne`/`!No` programming writes; `!S…` modem diagnostics; `!Z…`
  Z-Wave passthrough; `!K`.
- `!D` only with every field validated client-side.

## Realtime events (Serial 3 / PC Log)

The panel connects out and pushes events (PC Log reports, comm type NET). Zone alarms,
arming changes, door access and realtime status arrive here — not as replies on the command
port. Format reference: D (LT-0872, LT-1035); formatter located in F; parser in L.

```
STX <CRC4> SP SP <acct5> SP &<min5> Z<e>\<LLL>\<fields…>\ CR
```
- `CRC4`: 4 ASCII hex, CRC-16/ARC (poly `0xA001` reflected, init 0) over the rest of the
  line after the CRC field. **[F+L]**
- `acct5` right-justified, space-padded. `&<min5>` (or `/<min5>`): minutes since the event
  occurred — the panel retries unacknowledged events for up to 45 days, so old events can
  arrive late.
- `LLL`: length from `Z` through CR.
- Reply to each frame: ACK `STX <acct5> 0x06 CR` on success, NAK `STX <acct5> 0x15 CR` on a
  bad CRC. **[L]** (D shows the ACK without STX; C4 and CR send it with.)
- Fields are `\`-terminated sub-messages: `t "XX` type, `z ddd"NAME` zone, `a ddd"NAME` area,
  `u ddddd"NAME` user, `v ddd"NAME` device/output, `e…` qualifiers, `c` path, `p`
  programming, `n` names. Inside names `\` is sent as `/` and `"` as `'`.
- **Names are padded to 16 characters when a panel option is set**, otherwise trimmed. **[F]**

Example: `Za\042\t "BU\z 003"FRONT DOOR\a 001"MAIN\` + CR.

| Event | Meaning | Type codes |
|-------|---------|------------|
| `Za` `Zr` `Zt` `Zw` `Zx` `Zy` `Zb` | Zone alarm, restore, trouble, fault, bypass, reset, force-arm | Zone type `BL FI BU SV PN EM A1 A2 CO` |
| `Zd` `Zh` `Zf` `Zk` `Zp` `Zi` | Low battery, missing, walk-test fail/verify, trip count, tamper | |
| `Zq` | Arming status | `OP` disarmed, `CL` armed, `LA` late to arm |
| `Zc` | Realtime status | Zone/door `DO DC HO FO`; output `ON OF PL TP MO` |
| `Zj` | Door access | `DA AA IA IT AP IC IL IN` |
| `Zs` | System message | **Number is in the type field** (`\t 070`); 000–999, L names 000–151 and 201 |
| `Zu` `Zl` `Zg` `Zm` `Ze` `Zn` | User code change, schedule, holiday, service code, equipment, lockdown | |

Special user numbers: 32764 remote command, 32765 swinger bypass, 32766 schedule, 32767
service. Special zones: 19/29/39 keypad panic/emergency/fire.

Other event dialects Remote Link parses on the same connection: lines starting `z`
("little z", where the zone type is a digit: `0` BL, `1` FI, `2` BU, `3` SV, `4` PN, `5` EM,
`6` A1, `7` A2) and Serial 1. The Crestron module's own numbering differs (`BU`→1, `FI`→2,
`BL`→3, `SV`→4, `PN`→5, `EM`→6, `A1`→7, `A2`→8; message type `x`→1, `a`→2, `r`→3, `t`→4,
`w`→5, `y`→6, `b`→7, `Zc DO`→8, `Zc DC`→9).

## Panel prerequisites and limits

- Remote key set; Remote Disarm enabled (else `-OO`). For events: PC Log reports with NET
  comm type, realtime status per zone, area open/close reports. **[CR help][D]**
- Capacity (F preset): XR150 8 areas / 8 devices; XR350 16 / 16; XR550 32 / 16. Users
  0001–9999, profiles 000–100 (wire limits). XT-series limits not established.
- Zones: 1–10 on-board; `k1`–`k4` for keypad-bus device `k`; 500+ LX-Bus.

## Discovery (SDDP)

The panel implements Control4's SDDP (not SSDP) on UDP `239.255.255.250:1902`. **[F]** The Control4 driver has no discovery
code of its own; it only declares `<search_type>dmp:security:XR550</search_type>`.

- Always on; no panel option gates it. **Ethernet only** (not Wi-Fi or cellular), once the
  link is up and the IP is non-zero.
- The panel binds port 1902 and joins the group. TTL 32. Datagrams over 512 bytes are dropped.

**Advertisement** — multicast, 1902 → 1902, once at start and again at 2/3 of `Max-Age`
(about every 60 s **[bench]**). Lines end CRLF; no blank line or body follows:
```
NOTIFY ALIVE SDDP/1.0
From: "192.168.1.50:1902"
Host: "xr150-<12 hex MAC>"
Max-Age: 90
Type: "dmp:security:XR150"
Primary-Proxy: "security"
Proxies: "security"
Manufacturer: "DMP"
Model: "XR150"
Driver: "dmp_security_panel.c4z"
```
No `OFFLINE` or `IDENTIFY` is ever sent, so a panel that goes away is only detected by
`Max-Age` expiry.

**Active search** — send `SEARCH <target> SDDP/1.0` + CRLF, optionally `Tran: <n>` + CRLF, to
the group. `<target>` matches when it is `*`, the exact `Type`, or a prefix of it ending at a
colon (`dmp:security`). The version must be exactly `1.0`.

Reply: `SDDP/1.0 200 OK` + the same headers, with `Tran: <n>` echoed after `Host` when the
request carried one. It is sent **unicast to the requester's address and port, and its
source port is the requester's port, not 1902** — do not filter replies on source port.

| Field | Value |
|-------|-------|
| `Type` / `Model` / host prefix | `dmp:security:XR150` / `XR150` / `xr150`, or `XR350`, or `XR550`, chosen from panel feature bits (which bit means which model is inferred **[bench]**) |
| `Host` | `<prefix>-<MAC as 12 hex>` — the same MAC as `?ZX1`. The serial number is not advertised |
| `From` | `<panel IP>:1902` |
| Quoting | All values are double-quoted except `Tran`, `Max-Age`, `Timeout` |

Needs a capture **[bench]**: the `Type` a real XR150 sends, the re-send interval in seconds,
whether a `SEARCH` sent unicast to the panel is answered, MAC case in `Host`.

## Open items needing a real panel

1. Trailing NUL on replies; which login mode port 2011 runs (pre-login `+V`).
2. 90 s idle `+V`; `-VB` on double login.
3. `!C` instant flag with the Instant Arm option on and off; the `--` arm gate.
4. `?WQ` restart-from-last-selector paging on a panel with more than 11 outputs.
5. `?P=` seed with short, lowercase and non-hex keys; `?U` area-mask bit order against known
   profile programming; whether `?P=` offset 40 carries an expire time on v182–190.
6. `!Q000O`, `!QD01S`, `!J01`, `!M01…`, `!D` + `?EM` round trip, full `?EM`/`?EI` paging.
7. `?ZL001`, `?Za01`, `?ZF01` against known programming; does `?Zi` accept a `Dnn`/`Fnn`
   selector, and how does a `?Zi` walk terminate (page cut, fill length); the keypad-bus device
   count bounding `?ZL`/`?Zl` slots; the text of `?ZF`'s short reply past the dense devices.
   `?ZG001`, `?ZK001`, `?ZH1`, `?ZH2` and `?ZQ` against known programming, the `?ZQ` mode byte's
   values, and the `?ZG` page tail (`----`, or `---` and an output character); the `?ZQ` record
   length at levels 114–170 (v213 gates the +15 at 171, L at 114); the key-fob numbers a panel
   sends (L: zones 400–449).
8. Whether v213 ever emits `HO`/`MO`; All/Perimeter area mapping.
9. `!P=`/`!U` round trip: write a user and a profile, read them back, delete the user; the
   blank date encoding; whether a deleted user still lists on `?P=`; the PIN read back after a
   write; whether schedule and private-door cell positions matter; writing a wireless private
   door; whether `!U000` stores anything; the read-back of menu byte 4 bits 3–6, of
   send-code-to-locks and of the temporary flag after a write.
10. `!E009<p><uuuu>` and `!E014` captures: the frame, the reply and the effect.

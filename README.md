<p align="center"><img src="clickbridge/static/logo.svg" alt="" width="96"></p>

# clickbridge — Zwift Click v2 → MyWhoosh

[![Release](https://img.shields.io/github/v/release/Johannes11833/zwift-cog-v2?sort=semver)](https://github.com/Johannes11833/zwift-cog-v2/releases)
[![Build](https://img.shields.io/github/actions/workflow/status/Johannes11833/zwift-cog-v2/release.yml?branch=main&label=build)](https://github.com/Johannes11833/zwift-cog-v2/actions/workflows/release.yml)
[![Image](https://img.shields.io/badge/ghcr.io-zwift--cog--v2-2496ED?logo=docker&logoColor=white)](https://github.com/Johannes11833/zwift-cog-v2/pkgs/container/zwift-cog-v2)
![Platforms](https://img.shields.io/badge/platform-amd64%20%7C%20arm64-lightgrey)
![Python](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
[![License: MIT](https://img.shields.io/github/license/Johannes11833/zwift-cog-v2)](LICENSE)
[![OpenBikeControl](https://img.shields.io/badge/protocol-OpenBikeControl-orange)](https://github.com/OpenBikeControl/openbikecontrol-protocol)

Connects to both Zwift Click v2 pucks over Bluetooth LE and forwards the button
presses to MyWhoosh over the local network, using the open
[OpenBikeControl](https://github.com/OpenBikeControl/openbikecontrol-protocol)
protocol. MyWhoosh supports this protocol natively.

```mermaid
flowchart LR
    L["Left puck<br/>− ← → ↑ ↓"] -- BLE --> BZ
    R["Right puck<br/>+ A B Y Z"] -- BLE --> BZ
    subgraph H["Linux host (e.g. Raspberry Pi)"]
        BZ["BlueZ"] <-- D-Bus --> B["clickbridge<br/>(Docker)"]
    end
    B -- "OpenBikeControl<br/>TCP :36867 + mDNS" --> M["MyWhoosh<br/>(PC, tablet, …)"]
    B -. "unlock challenge<br/>(optional)" .-> Z[("Zwift API")]
```

## Run

```bash
rfkill unblock bluetooth && bluetoothctl power on   # if Bluetooth is off
docker compose up --build -d
docker compose logs -f
```

The image is based on `python:3.13-alpine` (~85 MB) and runs on amd64 and
arm64, e.g. a Raspberry Pi Zero 2 W. On a Pi, use a **64-bit** OS
(`dpkg --print-architecture` must print `arm64`): on 32-bit (armhf) there is no
prebuilt `dbus-fast` wheel.

Released images are published to GHCR, so a Pi doesn't have to build anything:

```bash
docker compose pull && docker compose up -d
```

The container reports its health (`docker ps` shows `healthy` / `unhealthy`) by
asking the status page every 30 s. Docker doesn't restart unhealthy containers
on its own; a watcher such as
[autoheal](https://github.com/willfarrell/docker-autoheal) can.

By default (`CONNECT_MODE=app`) the bridge only connects to the pucks while
MyWhoosh is connected to it, like Zwift does during a ride. Between rides the
pucks are left alone so they can sleep and save battery:

1. In MyWhoosh, open the connection/pairing screen and pick the
   **OpenBikeControl** controller called "Zwift Click v2". MyWhoosh must be on
   the same LAN (same subnet, no client isolation).
2. The log shows `app connected from ...`, then the bridge starts scanning.
   Press a button on each puck to wake it.
3. When MyWhoosh closes, the pucks are released after `APP_DISCONNECT_GRACE`
   seconds (default 30).

Unpair the Click from other apps first: a puck only accepts one connection at a
time. In the log you should see:

```
obc    app connected from 192.168.178.40:51234
ble    right puck XX:XX:..: connected, handshake accepted
bridge right plus      pressed  -> Shift Up (0x01)
```

To debug without MyWhoosh, either set `CONNECT_MODE=always` (pucks stay
connected, presses are logged), or run the stand-in client, which counts as a
connected app. The client needs `pip install zeroconf`:

```bash
python -m clickbridge.obc_client      # discovers via mDNS, prints button events
```

## Status page

<table>
  <tr>
    <td align="center" width="50%">
      <a href="docs/status-page-light.png"><img src="docs/status-page-light.png" alt="Status page in light mode"></a>
      <br><sub><b>Light mode</b></sub>
    </td>
    <td align="center" width="50%">
      <a href="docs/status-page-dark.png"><img src="docs/status-page-dark.png" alt="Status page in dark mode"></a>
      <br><sub><b>Dark mode</b></sub>
    </td>
  </tr>
</table>

<p align="center"><sub>During a ride: MyWhoosh and both pucks connected, <b>+</b> held on the right puck. The theme follows your system setting.</sub></p>

The bridge serves a small status page at `http://<host>:8080` (`WEB_PORT`), so
you can check it from any browser on your LAN, e.g. the tablet running MyWhoosh.
It shows live:

- whether MyWhoosh is connected (and which app and version)
- each puck: connected, searching or restarting, battery, lock state, and which
  buttons are pressed right now; hover over a button to see what it does
  (dimmed: not mapped, or not supported by the connected app)
- the Zwift sign-in: when it last unlocked the left puck, and a warning when the
  sign-in has expired or an unlock failed
- the log, with a filter and a "warnings only" switch

Served over HTTPS, e.g. behind a reverse proxy like Nginx Proxy Manager with a
certificate, the page can be installed as an app on Android, iOS or desktop
(browser menu → *Install app* / *Add to Home Screen*). It then opens in its own
window. Over plain HTTP, browsers only offer a bookmark.

It is read-only and has no login: anyone on your network can see it, including
puck addresses and IPs in the log. Set `WEB_HOST=127.0.0.1` to keep it on the
host, or `WEB_PORT=0` to turn it off.

## Configuration (environment, see docker-compose.yml)

| Variable               | Default                                | Meaning                                                                                          |
| ---------------------- | -------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `LOG_LEVEL`            | `INFO`                                 | `DEBUG` logs every raw BLE frame                                                                 |
| `CONNECT_MODE`         | `app`                                  | `app`: connect pucks only while MyWhoosh is connected; `always`: keep them connected (debugging) |
| `APP_DISCONNECT_GRACE` | `30`                                   | seconds to keep the pucks after the app disconnects                                              |
| `APP_TIMEOUT`          | `30`                                   | drop an app that sent keep-alives (MyWhoosh) after this many silent seconds                      |
| `CLICK_SIDES`          | `left,right`                           | which pucks to connect                                                                           |
| `RIGHT_SIDE_ONLY`      | `false`                                | connect only the right puck; **B** shifts down                                                   |
| `LEFT_PUCK_RESET`      | `true`                                 | reboot the left puck whenever Zwift's lock kicks in (see below)                                  |
| `ZWIFT_TOKEN_FILE`     | `zwift-token.json` (Docker: `/data/…`) | Zwift sign-in that unlocks the left puck instead (see below)                                     |
| `RIGHT_IDLE_RESET`     | `50`                                   | right puck alone: restart it after this many idle seconds, before it sleeps (`0`: off)           |
| `OBC_NAME`             | `Zwift Click v2`                       | name shown in MyWhoosh                                                                           |
| `OBC_PORT`             | `36867`                                | TCP port                                                                                         |
| `WEB_PORT`             | `8080`                                 | port of the status page (`0`: off)                                                               |
| `WEB_HOST`             | `0.0.0.0`                              | address the status page listens on (`127.0.0.1`: this machine only)                              |
| `ADVERTISE_IP`         | default-route IP                       | LAN address announced over mDNS                                                                  |
| `NOTIFY_URLS`          | –                                      | where to send notifications, space separated, best set in `.env` ([Notifications](#notifications)) |
| `LOW_BATTERY`          | `20`                                   | battery % at which a puck is reported low (`0`: off)                                             |
| `BUTTON_MAP`           | see below                              | change what the buttons do, e.g. `z=40:03;y=37` ([Button mapping](#button-mapping))              |

## Notifications

The bridge can tell you when something needs your attention:

- **low battery:** a puck at or below `LOW_BATTERY` % (default 20). Once per puck,
  and again only after its coin cell was replaced.
- **Zwift sign-in expired**, or the left puck's **unlock failing** 3 times in a row
  (e.g. no internet). Once, and again only after it worked in between.

Targets are URLs in the same format as [Apprise](https://github.com/caronc/apprise),
for these services (no extra dependencies):

| Service    | URL                                                                     |
| ---------- | ----------------------------------------------------------------------- |
| Telegram   | `tgram://<bot_token>/<chat_id>[/<chat_id>…]`                            |
| ntfy       | `ntfy://<topic>` (ntfy.sh) or `ntfys://<host>/<topic>`; for protected topics `ntfys://<token>@<host>/<topic>` or `ntfys://<user>:<password>@<host>/<topic>` |
| Gotify     | `gotifys://<host>[/<path>]/<app_token>`                                  |
| Discord    | `discord://<webhook_id>/<webhook_token>`                                |
| Pushover   | `pover://<user_key>@<app_token>`                                         |
| Webhook    | `jsons://[<user>:<password>@]<host>/<path>`: POSTs `{"title", "message", "type"}`, e.g. to a Home Assistant webhook |

`ntfy://`, `gotify://` and `json://` use plain HTTP, the `…s://` variants HTTPS.
The URLs contain secrets, so put them in a `.env` file next to `docker-compose.yml`
(git-ignored; see `.env.example`), not in `docker-compose.yml` itself:

```bash
echo 'NOTIFY_URLS=tgram://123456789:AAbbCC…/987654321' >> .env   # several: space separated
chmod 600 .env
```

Docker Compose passes it to the container, and the VS Code launch configurations
load it too. The log and the status page only ever show the start of each URL.
To check the setup:

```bash
docker compose run --rm clickbridge python -m clickbridge.notify_test   # Docker
set -a; . ./.env; set +a; python -m clickbridge.notify_test             # local
```

**Telegram:** message [@BotFather](https://t.me/BotFather), send `/newbot` and
follow the steps to get the bot token. Then send your new bot any message and open
`https://api.telegram.org/bot<token>/getUpdates`: the number after `"chat":{"id":`
is your chat id.

## Button mapping

Each button sends one or more OpenBikeControl actions to the app. The defaults:

| Puck  | Button (`BUTTON_MAP` name) | Default action                                      |
| ----- | -------------------------- | --------------------------------------------------- |
| right | `+` (`plus`)               | `01` Shift Up                                       |
| right | A (`a`)                    | `14` Select                                         |
| right | B (`b`)                    | `15` Back (`RIGHT_SIDE_ONLY=true`: `02` Shift Down) |
| right | Y (`y`)                    | `16` Menu                                           |
| right | Z (`z`)                    | `40` Camera View                                    |
| left  | `−` (`minus`)              | `02` Shift Down                                     |
| left  | ↑ (`nav_up`)               | `10` Up                                             |
| left  | ↓ (`nav_down`)             | `11` Down                                           |
| left  | ← (`nav_left`)             | `18` Steer Left                                     |
| left  | → (`nav_right`)            | `19` Steer Right                                    |

`BUTTON_MAP` overrides single buttons, separated by `;`. The format is
`button=id[:value][,id[:value]…]`, all hex:

- `z=40:03`: Z sends Camera View with value `03` (an app-specific camera)
- `y=37`: Y sends U-Turn
- `a=14,33`: A sends Select and Pause
- `b=`: B does nothing

The value is sent on press and defaults to `01`; the release always sends `00`.

All actions defined by OpenBikeControl
([PROTOCOL.md](https://github.com/OpenBikeControl/openbikecontrol-protocol)):

| ID   | Action      | ID        | Action              |
| ---- | ----------- | --------- | ------------------- |
| `01` | Shift Up    | `20`      | Emote               |
| `02` | Shift Down  | `21`      | Push to Talk        |
| `03` | Gear Set    | `24`      | Screenshot          |
| `10` | Up          | `30`      | Increase Difficulty |
| `11` | Down        | `31`      | Decrease Difficulty |
| `12` | Left        | `32`      | Skip Interval       |
| `13` | Right       | `33`      | Pause               |
| `14` | Select      | `34`      | Resume              |
| `15` | Back        | `35`      | Lap                 |
| `16` | Menu        | `37`      | U-Turn              |
| `17` | Home        | `40`      | Camera View         |
| `18` | Steer Left  | `44`      | HUD Toggle          |
| `19` | Steer Right | `45`      | Map Toggle          |
| `1A` | Brake       | `50`–`52` | Power-up 1–3        |

Which actions do something depends on the app. On connect, MyWhoosh lists the
actions it supports (see the log, and dimmed buttons on the status page).

## The left puck's lock

Zwift's Click v2 firmware locks the **left** puck (−, arrows); the right puck
(+, A, B, Y, Z) is never locked. A locked puck stays connected but suppresses
button presses. Right after booting it works, and about **50 seconds** later it
locks, unless it was unlocked by Zwift. The puck announces its state in a
vendor message (`ff 05 00 ea 05 <len> <protobuf>`, field 2: `1` = locked).

The bridge handles this in one of two ways.

### With a Zwift sign-in: unlock it (recommended)

When the left puck connects, it sends a challenge (`ff 03 00 <payload>`). The
Zwift game forwards it to Zwift's unlock service and writes the signed answer
back (`ff 04 00 <reply>`); the bridge does the same with your Zwift account. Sign
in once (a free account is enough):

```bash
docker compose run --rm clickbridge python -m clickbridge.zwift_login   # Docker
python -m clickbridge.zwift_login                                       # local
```

It asks for your Zwift email and password, sends them to Zwift once, and stores
only a session token in `data/zwift-token.json` (`ZWIFT_TOKEN_FILE`). Treat
that file like a password. `--logout` deletes it. Then restart the bridge.

This uses Zwift's unofficial API, the way the Zwift game does (approach
documented by [zwiftboard](https://github.com/thomaschampagne/zwiftboard)). It
may break if Zwift changes it, and using it may not be covered by Zwift's terms.
If the unlock fails (no internet, sign-in expired), the bridge falls back to the
restart below and logs a warning. An expired sign-in is noted in the token file,
so later starts say so right away instead of retrying; signing in again clears it.

A side effect: with both pucks connected and unlocked, their LEDs turn off
after a while, as they do with Zwift, which saves battery. Without the unlock
they stay solid blue the whole time.

### Without a sign-in: restart it

By default (`LEFT_PUCK_RESET=true`), the bridge reboots the left puck
(`RESET`, `0x18`) as soon as it reports "locked", never in the middle of a
press. It comes back unlocked for the next ~50 seconds. Each restart leaves the
left buttons unresponsive for about **4–6 seconds**, about once a minute.

### The right puck on its own

A right puck without its left partner falls asleep about **65 seconds** after
its last button press (and its LED keeps blinking). Nothing we can send keeps
it awake, so with `RIGHT_SIDE_ONLY=true`, or while the left puck is away, the
bridge restarts it after `RIGHT_IDLE_RESET` (50) idle seconds instead. While the
left puck is connected, the right one stays awake on its own.

## Layout

- `clickbridge/zwift_protocol.py`: Click v2 UUIDs, handshake and frame parsing (pure, unit tested)
- `clickbridge/ble.py`: scanning, connecting and reconnecting via bleak/BlueZ
- `clickbridge/obc.py`: OpenBikeControl TCP server and mDNS advertisement
- `clickbridge/mapping.py`: button → action mapping
- `clickbridge/notify.py`, `notify_test.py`: notifications (Apprise-style URLs) and the events that trigger them
- `clickbridge/web.py`, `static/index.html`: status page (HTTP + Server-Sent Events, no dependencies)
- `clickbridge/zwift_unlock.py`, `zwift_login.py`: Zwift sign-in and the left puck's unlock
- `tests/`: run with `python -m unittest discover tests`

Protocol knowledge comes from the public parts of
[BikeControl](https://github.com/jonasbark/swiftcontrol) and
[zwiftplay](https://github.com/ajchellew/zwiftplay); the unlock and the right puck's
idle behaviour from [zwiftboard](https://github.com/thomaschampagne/zwiftboard) and
[swift-click](https://github.com/benoitzelsmann/swift-click).

## License

[MIT](LICENSE). Not affiliated with or endorsed by Zwift or MyWhoosh.

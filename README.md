# clickbridge — Zwift Click v2 → MyWhoosh

Connects to both Zwift Click v2 pucks over Bluetooth LE and forwards the button
presses to MyWhoosh over the local network, using the open
[OpenBikeControl](https://github.com/OpenBikeControl/openbikecontrol-protocol)
protocol. MyWhoosh supports this protocol natively.

```
Click v2 pucks ──BLE──> [Linux host: BlueZ ⇄ D-Bus ⇄ container] ──TCP :36867 / mDNS──> MyWhoosh (PC, tablet, ...)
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
docker login ghcr.io          # only while the repo/package is private (PAT with read:packages)
docker compose pull && docker compose up -d
```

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

## Configuration (environment, see docker-compose.yml)

| Variable          | Default            | Meaning |
|-------------------|--------------------|---------|
| `LOG_LEVEL`       | `INFO`             | `DEBUG` logs every raw BLE frame |
| `CONNECT_MODE`    | `app`              | `app`: connect pucks only while MyWhoosh is connected; `always`: keep them connected (debugging) |
| `APP_DISCONNECT_GRACE` | `30`          | seconds to keep the pucks after the app disconnects |
| `APP_TIMEOUT`     | `30`               | drop an app that sent keep-alives (MyWhoosh) after this many silent seconds |
| `CLICK_SIDES`     | `left,right`       | which pucks to connect |
| `RIGHT_SIDE_ONLY` | `false`            | connect only the right puck; **B** shifts down |
| `LEFT_PUCK_RESET` | `true`             | reboot the left puck whenever Zwift's lock kicks in (see below) |
| `OBC_NAME`        | `Zwift Click v2`   | name shown in MyWhoosh |
| `OBC_PORT`        | `36867`            | TCP port |
| `ADVERTISE_IP`    | default-route IP   | LAN address announced over mDNS |
| `BUTTON_MAP`      | see `mapping.py`   | e.g. `plus=01;minus=02;z=40:03` (hex OpenBikeControl ids, optional `:value` sent on press, default 01) |

Default mapping: `+` Shift Up, `−` Shift Down, ↑/↓ Up/Down, ←/→ Steer
Left/Right, A Select, B Back, Y Menu, Z Camera View.

## The left puck's lock, and the restart workaround

Zwift's Click v2 firmware locks the **left** puck (−, arrows). The right puck
(+, A, B, Y, Z) is never locked. A locked puck stays connected and keeps
reporting its battery, but suppresses button presses. Only Zwift can unlock it:
the puck sends a cryptographic challenge that only Zwift's servers can answer.

What we observed on our pucks:

- Right after it boots, the left puck reports buttons. About **50 seconds**
  later it locks.
- The puck announces its lock state in a vendor message
  (`ff 05 00 ea 05 <len> <protobuf>`, field 2: `1` = locked, `0` = unlocked).
- A **RESET** command (`0x18`) reboots it. It reconnects unlocked and works
  again for the next ~50 seconds.

So by default (`LEFT_PUCK_RESET=true`), the bridge reboots the left puck as soon
as it reports "locked", but never in the middle of a press. Each restart leaves
the left buttons unresponsive for about **4–6 seconds**, about once a minute;
presses in that window are lost. The right puck is unaffected. In our tests:
four restarts in four minutes, every left button working in between, no errors.

Alternatives:

- `RIGHT_SIDE_ONLY=true`: never use the left puck, and shift down with **B**.
  No gaps.
- Briefly connect the Click in the Zwift app (a free account is enough). This
  reportedly unlocks it for about 24 hours.

## Releases

[release-please](https://github.com/googleapis/release-please) reads the
conventional commits on `main` and keeps a release PR open with the next
version and `CHANGELOG.md`. Merging that PR tags the release, and the same
workflow builds the image for amd64 and arm64 and pushes it to
`ghcr.io/johannes11833/zwift-cog-v2` as `X.Y.Z`, `X.Y` and `latest`. Pull
requests only build the image; a manual run ("Run workflow") pushes it tagged
with the branch name, for testing.

## Layout

- `clickbridge/zwift_protocol.py`: Click v2 UUIDs, handshake and frame parsing (pure, unit tested)
- `clickbridge/ble.py`: scanning, connecting and reconnecting via bleak/BlueZ
- `clickbridge/obc.py`: OpenBikeControl TCP server and mDNS advertisement
- `clickbridge/mapping.py`: button → action mapping
- `tests/`: run with `python -m unittest discover tests`

Protocol knowledge comes from the public parts of
[BikeControl](https://github.com/jonasbark/swiftcontrol) and
[zwiftplay](https://github.com/ajchellew/zwiftplay).

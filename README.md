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
| `CLICK_SIDES`     | `left,right`       | which pucks to connect |
| `RIGHT_SIDE_ONLY` | `false`            | connect only the right puck; **B** shifts down |
| `OBC_NAME`        | `Zwift Click v2`   | name shown in MyWhoosh |
| `OBC_PORT`        | `36867`            | TCP port |
| `ADVERTISE_IP`    | default-route IP   | LAN address announced over mDNS |
| `BUTTON_MAP`      | see `mapping.py`   | e.g. `plus=01;minus=02;z=40,20` (hex OpenBikeControl ids) |

Default mapping: `+` Shift Up, `−` Shift Down, ↑/↓ Up/Down, ←/→ Steer
Left/Right, A Select, B Back, Y Menu, Z Camera View.

## Known limitation: the left puck is locked by Zwift

Zwift's Click v2 firmware locks the **left** puck (−, arrows): it stops
reporting button presses about a minute after connecting unless the puck was
"unlocked" by Zwift within roughly the last 24 hours. The right puck (+, A, B, Y,
Z) is not locked. Workarounds:

- Briefly connect the Click in the Zwift app (a free account is enough) about
  once a day. After that, the left puck also works with this bridge.
- Or set `RIGHT_SIDE_ONLY=true` and shift down with **B**.

BikeControl's "restart the left puck every minute" workaround is closed source
and not implemented here.

## Layout

- `clickbridge/zwift_protocol.py`: Click v2 UUIDs, handshake and frame parsing (pure, unit tested)
- `clickbridge/ble.py`: scanning, connecting and reconnecting via bleak/BlueZ
- `clickbridge/obc.py`: OpenBikeControl TCP server and mDNS advertisement
- `clickbridge/mapping.py`: button → action mapping
- `tests/`: run with `python -m unittest discover tests`

Protocol knowledge comes from the public parts of
[BikeControl](https://github.com/jonasbark/swiftcontrol) and
[zwiftplay](https://github.com/ajchellew/zwiftplay).

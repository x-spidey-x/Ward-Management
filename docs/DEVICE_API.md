# Device API (for the hardware team: Harsha, Binura)

Server: the hosted site `https://ward-management-61q9.vercel.app` (HTTPS only; plain HTTP gets a
308 redirect, which the ESP32 does not follow for a POST), or a local server
`http://<server-ip>:8000`. The firmware does all HTTPS work in `CloudLink.h` (same file in all three
firmware folders, like `SdLogger.h`).

## Device keys

Every board has its own key (`X-Device-Key`). The server stores only a SHA-256 hash of it, in the
`devices` table. Demo keys (from `seed.py`, replace before real use):

| Device | Kind | ESP-NOW id | Bed | Key |
|---|---|---|---|---|
| `bed-1` | bed_button | 1 | A1 | `demo-key-bed-1` |
| `wearable-1` | wearable | 5 | A1 | `demo-key-wearable-1` |
| `gateway-1` | gateway | - | - | `demo-key-gateway-1` |

The old per-bed keys `demo-key-bed-1` ... `demo-key-bed-6` (`Bed.device_key`) still work for alerts,
but a board needs a `devices` entry to send heartbeats.

## Sending an alert

```
POST  <server>/api/alerts/device
Headers:  Content-Type: application/json
          X-Device-Key: <the key of this board>
Body:     {"source": "bedside_button"}      (or "wearable")
Gateway:  {"source": "bedside_button", "node_id": 1}   node_id = ESP-NOW deviceId of the board
```

- A bed button or wearable with its own key: the server takes the bed from the device registry, and
  the source from the device kind (a wearable's alerts always show as `wearable`).
- The gateway (Central Receiver) forwards alerts it heard over ESP-NOW with its own key plus
  `node_id`. The server finds that board and its bed. Its copy and the board's own copy become one
  alert (`duplicate: true` for the second).

Replies:

| Code | Meaning | What the device must do |
|---|---|---|
| 200 | Alert received (this is the ACK). `{"status":"received","alert_id":12,"duplicate":false}` | Stop retrying. Show confirmation (LED). |
| 401 | Unknown device key | Do not retry. Check the key. |
| 403 | Device not assigned to a bed, or unknown `node_id` (gateway) | Do not retry. Fix the registry or `node_id`. |
| 400 | Gateway alert without `node_id` | Firmware bug: always send `node_id` from the gateway. |
| no reply / timeout / 5xx | Server or network problem | Keep the alert in a buffer, sound the local buzzer, retry every few seconds until ACK. |

`duplicate: true` means the bed already has an open alert; the nurse station is re-sounded, which is fine.

## Heartbeat (device status)

```
POST  <server>/api/devices/heartbeat           every 30 s
Headers:  Content-Type: application/json
          X-Device-Key: <the key of this board>
Body:     {"rssi": -61, "uptime_s": 1234, "fw_version": "bed-2.0.0", "ip": "192.168.1.40",
           "battery_pct": 87}                  all fields optional; battery_pct only with a battery monitor
Reply:    200 {"status":"ok","device":"bed-1","heartbeat_s":30}     401 = unknown key
```

The server stores the values and `last_seen`, and pushes a `device_status` event to the nurse
stations. A board is shown **offline** when nothing (heartbeat or alert) arrived for
`DEVICE_OFFLINE_SECONDS` (default 75 s, so 2 missed beats). The firmware skips the heartbeat while an
alert waits for its ACK; the gateway also skips it while its alarm sounds.

Staff can read the list at `GET /api/devices` (login needed).

## Live push to the nurse station

Alert and device events go to the nurse page over the WebSocket (`/api/alerts/ws`, local server) and
over Supabase Realtime (hosted site, channel `ward-events`). The Supabase messages carry no patient
data: only alert id/status/bed/source and device status. The page then fetches details with the
nurse's login. Events: `alert_created`, `alert_repeat`, `alert_updated`, `device_status`.

## Rules the firmware must follow (fail-safe design)

1. Debounce the button and never lose a press (use an interrupt).
2. Write every press to the SD card (time, bed, sent/not sent) before sending.
   Implemented in each firmware folder's `SdLogger.h`: file `/alertlog.csv` on a FAT32 microSD card
   (SPI: CS GPIO5, SCK GPIO18, MISO GPIO19, MOSI GPIO23), columns
   `boot_id,uptime_ms,epoch_utc,device_id,event,seq,detail`. Events: `BOOT`, `PRESS` (written before
   ESP-NOW and HTTP), `ESPNOW_SENT`, `HTTP_ACK`, `HTTP_FAIL`, `HTTP_REJECT`, `WIFI_UP`; the receiver logs
   `RX_ALERT`, `FWD_ACK`, `FWD_FAIL`, `FWD_REJECT`, `MUTE`, `CLEAR`, `WIFI_UP`. `seq` is the ESP-NOW `msgCounter`.
   `epoch_utc` is 0 until NTP sets the clock. A missing card never blocks an alert.
3. Retry until ACK. Never give up silently.
4. If the network is down, sound the local buzzer so staff nearby still know.
5. On battery backup, keep sending alerts and warn when the battery is low.
6. Reconnect Wi-Fi by yourself (`cloud::service()` tries every 15 s without blocking) and send a
   waiting alert as soon as Wi-Fi is back.
7. Use HTTPS with certificate checking (`CloudLink.h` holds the root CAs: GTS Root R1, ISRG Root X1
   and X2). Never use `setInsecure()`.

## Not built yet (agree with the software team)

- Battery monitor (ADC divider) to fill `battery_pct` and drive a low-battery LED.
- Admin screen to register devices and assign them to beds (today: `seed.py` / database).
- Wearable linked to a patient instead of a bed.
- Request signing (HMAC) and ESP-NOW encryption.

## Testing without hardware

```
python device_simulator/simulate_button.py --key demo-key-bed-1
python device_simulator/simulate_button.py --key demo-key-gateway-1 --node-id 5
python device_simulator/simulate_button.py --key demo-key-wearable-1 --heartbeat 3
python device_simulator/simulate_button.py --url https://ward-management-61q9.vercel.app --key demo-key-bed-1
```

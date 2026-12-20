"""Pretends to be a bedside button / wearable / gateway so the software team can test without hardware.

Usage:
    python simulate_button.py --key demo-key-bed-1
    python simulate_button.py --key demo-key-wearable-1 --source wearable --url https://ward-management-61q9.vercel.app
    python simulate_button.py --key demo-key-gateway-1 --node-id 5          # gateway forwarding board 5
    python simulate_button.py --key demo-key-bed-1 --heartbeat 3            # 3 status heartbeats, no alert

It also shows the retry behaviour the real firmware must copy: keep retrying until the server
replies HTTP 200 (the ACK). Only standard-library modules are used. See docs/DEVICE_API.md.
"""
import argparse
import json
import random
import time
import urllib.error
import urllib.request


def post(url: str, key: str, body: dict, timeout: float = 5):
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-Device-Key": key},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def send_alert(url: str, key: str, source: str, max_attempts: int, node_id=None) -> bool:
    body = {"source": source}
    if node_id is not None:
        body["node_id"] = node_id
    for attempt in range(1, max_attempts + 1):
        started = time.perf_counter()
        try:
            reply = post(url + "/api/alerts/device", key, body)
            print(f"ACK received on attempt {attempt} in {time.perf_counter() - started:.2f} s: {reply}")
            return True
        except urllib.error.HTTPError as err:
            print(f"Attempt {attempt}: server rejected the alert ({err.code}) {err.read().decode()}")
            if err.code in (400, 401, 403):
                return False  # wrong key / registry problem: retrying will not help
        except Exception as err:  # network down, server off, timeout
            print(f"Attempt {attempt}: no ACK ({err}). Local buzzer ON, alert kept in buffer.")
        time.sleep(min(2 * attempt, 10))
    return False


def send_heartbeats(url: str, key: str, count: int, interval: float) -> bool:
    started_at = time.time()
    for n in range(1, count + 1):
        body = {
            "rssi": random.randint(-75, -50),
            "uptime_s": int(time.time() - started_at) + 60,
            "fw_version": "simulator-1.0",
            "ip": "127.0.0.1",
        }
        try:
            reply = post(url + "/api/devices/heartbeat", key, body)
            print(f"Heartbeat {n}/{count}: {reply}")
        except urllib.error.HTTPError as err:
            print(f"Heartbeat {n}/{count}: rejected ({err.code}) {err.read().decode()}")
            return False
        except Exception as err:
            print(f"Heartbeat {n}/{count}: failed ({err})")
        if n < count:
            time.sleep(interval)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Simulate an emergency button press or device heartbeats")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--key", required=True, help="device key (see docs/DEVICE_API.md)")
    parser.add_argument("--source", default="bedside_button", choices=["bedside_button", "wearable"])
    parser.add_argument("--node-id", type=int, default=None, help="gateway only: ESP-NOW id of the board")
    parser.add_argument("--attempts", type=int, default=5)
    parser.add_argument("--heartbeat", type=int, default=0, metavar="N",
                        help="send N heartbeats (every --interval s) instead of an alert")
    parser.add_argument("--interval", type=float, default=30)
    args = parser.parse_args()
    base = args.url.rstrip("/")
    if args.heartbeat:
        send_heartbeats(base, args.key, args.heartbeat, args.interval)
    else:
        ok = send_alert(base, args.key, args.source, args.attempts, args.node_id)
        print("Alert delivered." if ok else "ALERT NOT DELIVERED - keep buzzer on and retry.")

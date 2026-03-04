"""
tobii_glasses_lsl.py — Tobii Pro Glasses 3 → LSL streams.

Connects to the Tobii Pro Glasses 3 wearable eye tracker via its
WebSocket API over WiFi and publishes two LSL outlets:

  1. "TobiiGlasses_Gaze" — 10 ch @ 50 Hz  (gaze2d, gaze3d, pupils, origin)
  2. "TobiiGlasses_IMU"  —  9 ch @ 100 Hz  (accel, gyro, magnetometer)

The glasses expose a WebSocket endpoint at ws://<address>/websocket
using the 'g3api' subprotocol.  This bridge subscribes to the
rudimentary gaze and IMU streams and pushes data to LSL.

Requirements:
    pip install pylsl websockets zeroconf

Usage:
    python tobii_glasses_lsl.py                             # auto-discover
    python tobii_glasses_lsl.py --address 192.168.75.51     # specific IP
"""

import argparse
import asyncio
import json
import signal
import sys
import time

import pylsl

try:
    import websockets
except ImportError:
    print("[TobiiGlasses LSL] ERROR: websockets not installed.")
    print("  → pip install websockets")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────────────────────────

STREAM_NAME_GAZE = "TobiiGlasses_Gaze"
STREAM_NAME_IMU  = "TobiiGlasses_IMU"

GAZE_HZ   = 50
IMU_HZ    = 100
WS_PORT   = 80       # glasses default HTTP/WS port

GAZE_CHANNELS = [
    "gaze2d_x", "gaze2d_y",
    "gaze3d_x", "gaze3d_y", "gaze3d_z",
    "pupil_left", "pupil_right",
    "gaze_origin_left_x", "gaze_origin_left_y", "gaze_origin_left_z",
]
GAZE_UNITS = {
    "gaze2d_x": "normalized", "gaze2d_y": "normalized",
    "gaze3d_x": "mm",  "gaze3d_y": "mm",  "gaze3d_z": "mm",
    "pupil_left": "mm", "pupil_right": "mm",
    "gaze_origin_left_x": "mm", "gaze_origin_left_y": "mm", "gaze_origin_left_z": "mm",
}

IMU_CHANNELS = [
    "accel_x", "accel_y", "accel_z",
    "gyro_x",  "gyro_y",  "gyro_z",
    "mag_x",   "mag_y",   "mag_z",
]
IMU_UNITS = {
    "accel_x": "m/s^2", "accel_y": "m/s^2", "accel_z": "m/s^2",
    "gyro_x": "deg/s",  "gyro_y": "deg/s",  "gyro_z": "deg/s",
    "mag_x": "uT",      "mag_y": "uT",      "mag_z": "uT",
}

# ── Graceful shutdown ────────────────────────────────────────────────────────

_running = True

def _sigint_handler(sig, frame):
    global _running
    print("\n[TobiiGlasses LSL] Shutting down...")
    _running = False

signal.signal(signal.SIGINT,  _sigint_handler)
signal.signal(signal.SIGTERM, _sigint_handler)

# ── Zeroconf discovery ───────────────────────────────────────────────────────

def discover_glasses(timeout: float = 5.0) -> str | None:
    """Try to find Tobii Pro Glasses 3 on the local network via zeroconf."""
    try:
        from zeroconf import ServiceBrowser, Zeroconf

        found = []

        class Listener:
            def add_service(self, zc, type_, name):
                info = zc.get_service_info(type_, name)
                if info and info.parsed_addresses():
                    addr = info.parsed_addresses()[0]
                    found.append(addr)
                    print(f"  [Discovery] Found glasses at {addr}")

            def remove_service(self, *a):
                pass

            def update_service(self, *a):
                pass

        zc = Zeroconf()
        # Tobii G3 advertises as _tobii-g3api._tcp.local.
        ServiceBrowser(zc, "_tobii-g3api._tcp.local.", Listener())
        time.sleep(timeout)
        zc.close()

        return found[0] if found else None
    except ImportError:
        print("  [Discovery] zeroconf not installed — skipping auto-discovery.")
        print("  → pip install zeroconf   OR   use --address <IP>")
        return None
    except Exception as exc:
        print(f"  [Discovery] Error: {exc}")
        return None

# ── LSL outlet helpers ───────────────────────────────────────────────────────

def _create_outlet(name, stream_type, channels, units, srate, source_id):
    info = pylsl.StreamInfo(
        name           = name,
        type           = stream_type,
        channel_count  = len(channels),
        nominal_srate  = srate,
        channel_format = pylsl.cf_float32,
        source_id      = source_id,
    )
    chns = info.desc().append_child("channels")
    for label in channels:
        ch = chns.append_child("channel")
        ch.append_child_value("label", label)
        ch.append_child_value("unit",  units.get(label, "unknown"))
        ch.append_child_value("type",  stream_type)

    acq = info.desc().append_child("acquisition")
    acq.append_child_value("manufacturer", "Tobii")
    acq.append_child_value("model", "Pro Glasses 3")

    return pylsl.StreamOutlet(info)

# ── Parse helpers ────────────────────────────────────────────────────────────

def _parse_gaze(data: dict) -> list[float]:
    """Extract 10-channel gaze sample from a Glasses 3 gaze object."""
    g2d = data.get("gaze2d", [0.0, 0.0])
    g3d = data.get("gaze3d", [0.0, 0.0, 0.0])

    eye_l = data.get("eyeleft", {})
    eye_r = data.get("eyeright", {})
    pupil_l = eye_l.get("pupildiameter", 0.0)
    pupil_r = eye_r.get("pupildiameter", 0.0)
    origin_l = eye_l.get("gazeorigin", [0.0, 0.0, 0.0])

    return [
        g2d[0] if len(g2d) > 0 else 0.0,
        g2d[1] if len(g2d) > 1 else 0.0,
        g3d[0] if len(g3d) > 0 else 0.0,
        g3d[1] if len(g3d) > 1 else 0.0,
        g3d[2] if len(g3d) > 2 else 0.0,
        pupil_l if pupil_l is not None else 0.0,
        pupil_r if pupil_r is not None else 0.0,
        origin_l[0] if len(origin_l) > 0 else 0.0,
        origin_l[1] if len(origin_l) > 1 else 0.0,
        origin_l[2] if len(origin_l) > 2 else 0.0,
    ]


def _parse_imu(data: dict) -> list[float]:
    """Extract 9-channel IMU sample from a Glasses 3 IMU object."""
    acc  = data.get("accelerometer", [0.0, 0.0, 0.0])
    gyro = data.get("gyroscope",     [0.0, 0.0, 0.0])
    mag  = data.get("magnetometer",  [0.0, 0.0, 0.0])

    return [
        acc[0]  if len(acc)  > 0 else 0.0,
        acc[1]  if len(acc)  > 1 else 0.0,
        acc[2]  if len(acc)  > 2 else 0.0,
        gyro[0] if len(gyro) > 0 else 0.0,
        gyro[1] if len(gyro) > 1 else 0.0,
        gyro[2] if len(gyro) > 2 else 0.0,
        mag[0]  if len(mag)  > 0 else 0.0,
        mag[1]  if len(mag)  > 1 else 0.0,
        mag[2]  if len(mag)  > 2 else 0.0,
    ]

# ── WebSocket streaming ─────────────────────────────────────────────────────

async def _stream(address: str, gaze_outlet, imu_outlet) -> None:
    """Connect to Glasses 3 WebSocket and stream gaze + IMU to LSL."""
    ws_url = f"ws://{address}/websocket"
    print(f"[TobiiGlasses LSL] Connecting to {ws_url}...")

    gaze_count  = 0
    imu_count   = 0
    last_report = time.time()
    msg_id      = 0

    try:
        async with websockets.connect(
            ws_url,
            subprotocols=["g3api"],
            ping_interval=10,
            ping_timeout=30,
            close_timeout=5,
        ) as ws:
            print("[TobiiGlasses LSL] WebSocket connected.")

            # Subscribe to rudimentary gaze stream.
            msg_id += 1
            await ws.send(json.dumps({
                "path": "rudimentary.send-event",
                "id": msg_id,
                "method": "POST",
                "body": ["gaze"],
            }))

            # Subscribe to rudimentary IMU stream.
            msg_id += 1
            await ws.send(json.dumps({
                "path": "rudimentary.send-event",
                "id": msg_id,
                "method": "POST",
                "body": ["imu"],
            }))

            # Some firmware versions use a different subscription path.
            # Also try the start-streams approach.
            msg_id += 1
            await ws.send(json.dumps({
                "path": "rudimentary.start-streams",
                "id": msg_id,
                "method": "POST",
                "body": None,
            }))

            print("[TobiiGlasses LSL] Subscribed to gaze + IMU. Streaming... (Ctrl+C to stop)\n")

            while _running:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                except websockets.exceptions.ConnectionClosed:
                    print("[TobiiGlasses LSL] WebSocket connection closed.")
                    break

                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue

                # Handle signal/event messages.
                body = msg.get("body", msg)

                # The glasses may wrap data in different formats depending
                # on firmware version.  Try common layouts.
                if isinstance(body, dict):
                    items = [body]
                elif isinstance(body, list):
                    items = body
                else:
                    continue

                ts = pylsl.local_clock()

                for item in items:
                    data_type = item.get("type", "")
                    data      = item.get("data", item)

                    if data_type == "gaze" or "gaze2d" in data:
                        sample = _parse_gaze(data)
                        gaze_outlet.push_sample(sample, ts)
                        gaze_count += 1

                    elif data_type == "imu" or "accelerometer" in data:
                        sample = _parse_imu(data)
                        imu_outlet.push_sample(sample, ts)
                        imu_count += 1

                # Status report every 5 s.
                now = time.time()
                if now - last_report >= 5.0:
                    dt = now - last_report
                    ghz = gaze_count / dt
                    ihz = imu_count / dt
                    print(f"  [TobiiGlasses LSL] Gaze: {gaze_count:>5d} ({ghz:5.1f} Hz)  "
                          f"IMU: {imu_count:>5d} ({ihz:5.1f} Hz)")
                    gaze_count  = 0
                    imu_count   = 0
                    last_report = now

    except ConnectionRefusedError:
        print(f"[TobiiGlasses LSL] ERROR: Connection refused at {ws_url}")
        print("  → Are the glasses powered on and connected to the same network?")
        print(f"  → Verify the address: {address}")
    except OSError as exc:
        print(f"[TobiiGlasses LSL] ERROR: {exc}")
        print("  → Check WiFi connection to the glasses.")

    # Stop streams (best effort).
    print("[TobiiGlasses LSL] Stopped.")

# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Tobii Pro Glasses 3 → LSL bridge")
    parser.add_argument("--address", default="",
                        help="Glasses IP or hostname (default: auto-discover via zeroconf)")
    args = parser.parse_args()

    address = args.address.strip()
    if not address:
        print("[TobiiGlasses LSL] No address specified — attempting auto-discovery...")
        address = discover_glasses(timeout=5.0)
        if not address:
            print("[TobiiGlasses LSL] ERROR: Could not discover glasses.")
            print("  → Specify manually:  python tobii_glasses_lsl.py --address <IP>")
            print("  → Or install zeroconf:  pip install zeroconf")
            sys.exit(1)
        print(f"[TobiiGlasses LSL] Using discovered address: {address}")

    # ── Create LSL outlets ───────────────────────────────────────────────────
    gaze_outlet = _create_outlet(
        STREAM_NAME_GAZE, "Gaze", GAZE_CHANNELS, GAZE_UNITS,
        GAZE_HZ, "tobii_glasses3_gaze",
    )
    print(f"[TobiiGlasses LSL] Outlet '{STREAM_NAME_GAZE}' created  "
          f"({len(GAZE_CHANNELS)} ch @ {GAZE_HZ} Hz)")

    imu_outlet = _create_outlet(
        STREAM_NAME_IMU, "IMU", IMU_CHANNELS, IMU_UNITS,
        IMU_HZ, "tobii_glasses3_imu",
    )
    print(f"[TobiiGlasses LSL] Outlet '{STREAM_NAME_IMU}' created  "
          f"({len(IMU_CHANNELS)} ch @ {IMU_HZ} Hz)")

    # ── Run async event loop ─────────────────────────────────────────────────
    asyncio.run(_stream(address, gaze_outlet, imu_outlet))


if __name__ == "__main__":
    main()

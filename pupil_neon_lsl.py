"""
pupil_neon_lsl.py — Pupil Labs Neon → LSL streams.

Connects to the Pupil Labs Neon wearable eye tracker via the
real-time API over WiFi and publishes two LSL outlets:

  1. "PupilNeon_Gaze" — 17 ch @ 200 Hz  (gaze, worn, pupils, eyeball center, optical axis)
  2. "PupilNeon_IMU"  — 10 ch @ 110 Hz  (accel, gyro, quaternion)

Eye events (fixations, blinks) are printed to console.

Requirements:
    pip install pylsl pupil-labs-realtime-api

Usage:
    python pupil_neon_lsl.py                  # auto-discover on network
    python pupil_neon_lsl.py --ip 192.168.1.5 # specific Companion phone IP
"""

import argparse
import signal
import sys
import threading
import time

import pylsl

try:
    from pupil_labs.realtime_api.simple import discover_one_device, Device
    from pupil_labs.realtime_api.streaming.gaze import (
        EyestateGazeData,
        EyestateEyelidGazeData,
        EyestateEyelidDualMonoGazeData,
        BinoAndDualMonoGazeData,
    )
except ImportError:
    print("[PupilNeon LSL] ERROR: pupil-labs-realtime-api not installed.")
    print("  → pip install pupil-labs-realtime-api")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────────────────────────

STREAM_NAME_GAZE = "PupilNeon_Gaze"
STREAM_NAME_IMU  = "PupilNeon_IMU"

GAZE_HZ = 200
IMU_HZ  = 110

GAZE_CHANNELS = [
    "gaze_x", "gaze_y", "worn",
    "pupil_diameter_left", "pupil_diameter_right",
    "eyeball_center_left_x", "eyeball_center_left_y", "eyeball_center_left_z",
    "eyeball_center_right_x", "eyeball_center_right_y", "eyeball_center_right_z",
    "optical_axis_left_x", "optical_axis_left_y", "optical_axis_left_z",
    "optical_axis_right_x", "optical_axis_right_y", "optical_axis_right_z",
]
GAZE_UNITS = {
    "gaze_x": "pixels", "gaze_y": "pixels", "worn": "boolean",
    "pupil_diameter_left": "mm", "pupil_diameter_right": "mm",
    "eyeball_center_left_x": "mm", "eyeball_center_left_y": "mm",
    "eyeball_center_left_z": "mm",
    "eyeball_center_right_x": "mm", "eyeball_center_right_y": "mm",
    "eyeball_center_right_z": "mm",
    "optical_axis_left_x": "normalized", "optical_axis_left_y": "normalized",
    "optical_axis_left_z": "normalized",
    "optical_axis_right_x": "normalized", "optical_axis_right_y": "normalized",
    "optical_axis_right_z": "normalized",
}

IMU_CHANNELS = [
    "accel_x", "accel_y", "accel_z",
    "gyro_x", "gyro_y", "gyro_z",
    "quat_x", "quat_y", "quat_z", "quat_w",
]
IMU_UNITS = {
    "accel_x": "m/s^2", "accel_y": "m/s^2", "accel_z": "m/s^2",
    "gyro_x": "deg/s", "gyro_y": "deg/s", "gyro_z": "deg/s",
    "quat_x": "normalized", "quat_y": "normalized",
    "quat_z": "normalized", "quat_w": "normalized",
}

# ── Graceful shutdown ────────────────────────────────────────────────────────

_running = True

def _sigint_handler(sig, frame):
    global _running
    print("\n[PupilNeon LSL] Shutting down...")
    _running = False

signal.signal(signal.SIGINT,  _sigint_handler)
signal.signal(signal.SIGTERM, _sigint_handler)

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
    acq.append_child_value("manufacturer", "Pupil Labs")
    acq.append_child_value("model", "Neon")

    return pylsl.StreamOutlet(info)

# ── Parse helpers ────────────────────────────────────────────────────────────

_EYESTATE_TYPES = (
    EyestateGazeData,
    EyestateEyelidGazeData,
    EyestateEyelidDualMonoGazeData,
    BinoAndDualMonoGazeData,
)

def _parse_gaze(g) -> list[float]:
    """Extract 17-channel gaze sample from a Neon gaze datum."""
    has_eyestate = isinstance(g, _EYESTATE_TYPES)
    return [
        g.x,
        g.y,
        1.0 if g.worn else 0.0,
        getattr(g, "pupil_diameter_left",  0.0) if has_eyestate else 0.0,
        getattr(g, "pupil_diameter_right", 0.0) if has_eyestate else 0.0,
        getattr(g, "eyeball_center_left_x",  0.0) if has_eyestate else 0.0,
        getattr(g, "eyeball_center_left_y",  0.0) if has_eyestate else 0.0,
        getattr(g, "eyeball_center_left_z",  0.0) if has_eyestate else 0.0,
        getattr(g, "eyeball_center_right_x", 0.0) if has_eyestate else 0.0,
        getattr(g, "eyeball_center_right_y", 0.0) if has_eyestate else 0.0,
        getattr(g, "eyeball_center_right_z", 0.0) if has_eyestate else 0.0,
        getattr(g, "optical_axis_left_x",  0.0) if has_eyestate else 0.0,
        getattr(g, "optical_axis_left_y",  0.0) if has_eyestate else 0.0,
        getattr(g, "optical_axis_left_z",  0.0) if has_eyestate else 0.0,
        getattr(g, "optical_axis_right_x", 0.0) if has_eyestate else 0.0,
        getattr(g, "optical_axis_right_y", 0.0) if has_eyestate else 0.0,
        getattr(g, "optical_axis_right_z", 0.0) if has_eyestate else 0.0,
    ]


def _parse_imu(imu) -> list[float]:
    """Extract 10-channel IMU sample from a Neon IMU datum."""
    return [
        imu.accel_data.x, imu.accel_data.y, imu.accel_data.z,
        imu.gyro_data.x,  imu.gyro_data.y,  imu.gyro_data.z,
        imu.quaternion.x, imu.quaternion.y, imu.quaternion.z, imu.quaternion.w,
    ]

# ── Streaming threads ───────────────────────────────────────────────────────

def _gaze_thread(device: Device, outlet: pylsl.StreamOutlet):
    count = 0
    last_report = time.time()
    print("[PupilNeon LSL] Gaze thread started.")

    while _running:
        g = device.receive_gaze_datum(timeout_seconds=1.0)
        if g is None:
            continue

        sample = _parse_gaze(g)
        outlet.push_sample(sample, pylsl.local_clock())
        count += 1

        now = time.time()
        if now - last_report >= 5.0:
            hz = count / (now - last_report)
            eyestate = isinstance(g, _EYESTATE_TYPES)
            tag = "+eyestate" if eyestate else "basic"
            print(f"  [Gaze]  {count:>5d} samples ({hz:5.1f} Hz) [{tag}]")
            count = 0
            last_report = now


def _imu_thread(device: Device, outlet: pylsl.StreamOutlet):
    count = 0
    last_report = time.time()
    print("[PupilNeon LSL] IMU thread started.")

    while _running:
        imu = device.receive_imu_datum(timeout_seconds=1.0)
        if imu is None:
            continue

        sample = _parse_imu(imu)
        outlet.push_sample(sample, pylsl.local_clock())
        count += 1

        now = time.time()
        if now - last_report >= 5.0:
            hz = count / (now - last_report)
            print(f"  [IMU]   {count:>5d} samples ({hz:5.1f} Hz)")
            count = 0
            last_report = now


def _events_thread(device: Device):
    """Print eye events (fixations, blinks) to console."""
    print("[PupilNeon LSL] Eye-events thread started.")

    while _running:
        ev = device.receive_eye_events(timeout_seconds=1.0)
        if ev is None:
            continue
        etype = type(ev).__name__
        print(f"  [Event] {etype} @ {ev.rtp_ts_unix_seconds:.3f}")

# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Pupil Labs Neon → LSL bridge")
    parser.add_argument("--ip", default="",
                        help="Companion phone IP (default: auto-discover via DNS-SD)")
    parser.add_argument("--port", type=int, default=8080,
                        help="Companion app port (default: 8080)")
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="Discovery timeout in seconds (default: 10)")
    parser.add_argument("--no-imu", action="store_true",
                        help="Disable IMU streaming")
    parser.add_argument("--no-events", action="store_true",
                        help="Disable eye-event logging")
    args = parser.parse_args()

    # ── Connect to device ─────────────────────────────────────────────────
    if args.ip:
        print(f"[PupilNeon LSL] Connecting to {args.ip}:{args.port}...")
        device = Device(address=args.ip, port=args.port)
    else:
        print(f"[PupilNeon LSL] Searching for Neon on the network (up to {args.timeout}s)...")
        device = discover_one_device(max_search_duration_seconds=args.timeout)
        if device is None:
            print("[PupilNeon LSL] ERROR: No Neon device found.")
            print("  -> Make sure the Companion app is running and on the same network.")
            print("  -> Or specify manually:  python pupil_neon_lsl.py --ip <PHONE_IP>")
            sys.exit(1)

    phone_name = getattr(device, "phone_name", "unknown")
    serial = getattr(device, "serial_number_neon", "unknown")
    print(f"[PupilNeon LSL] Connected — phone: {phone_name}, serial: {serial}")

    # ── Create LSL outlets ────────────────────────────────────────────────
    gaze_outlet = _create_outlet(
        STREAM_NAME_GAZE, "Gaze", GAZE_CHANNELS, GAZE_UNITS,
        GAZE_HZ, "pupil_neon_gaze",
    )
    print(f"[PupilNeon LSL] Outlet '{STREAM_NAME_GAZE}' created  "
          f"({len(GAZE_CHANNELS)} ch @ {GAZE_HZ} Hz)")

    imu_outlet = None
    if not args.no_imu:
        imu_outlet = _create_outlet(
            STREAM_NAME_IMU, "IMU", IMU_CHANNELS, IMU_UNITS,
            IMU_HZ, "pupil_neon_imu",
        )
        print(f"[PupilNeon LSL] Outlet '{STREAM_NAME_IMU}' created  "
              f"({len(IMU_CHANNELS)} ch @ {IMU_HZ} Hz)")

    # ── Launch streaming threads ──────────────────────────────────────────
    threads = []

    t_gaze = threading.Thread(target=_gaze_thread, args=(device, gaze_outlet), daemon=True)
    t_gaze.start()
    threads.append(t_gaze)

    if imu_outlet:
        t_imu = threading.Thread(target=_imu_thread, args=(device, imu_outlet), daemon=True)
        t_imu.start()
        threads.append(t_imu)

    if not args.no_events:
        t_ev = threading.Thread(target=_events_thread, args=(device,), daemon=True)
        t_ev.start()
        threads.append(t_ev)

    print(f"\n[PupilNeon LSL] Streaming {len(threads)} channels... (Ctrl+C to stop)\n")

    # ── Wait for shutdown ─────────────────────────────────────────────────
    try:
        while _running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass

    device.close()
    print("[PupilNeon LSL] Stopped.")


if __name__ == "__main__":
    main()

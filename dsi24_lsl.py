"""
dsi24_lsl.py — DSI-24 EEG headset → LSL stream.

Connects to the Wearable Sensing DSI-24 dry EEG headset via Bluetooth
(serial COM port), reads 24 channels at 300 Hz, and pushes every sample
to an LSL outlet named "DSI24".

The DSI API is loaded from the official DSI_API directory.  The DLL and
header (DSI.h) must be present in that directory.

Requirements:
    pip install pylsl
    DSI API v1.15.0 at the path below (ships with the headset)

Usage:
    python dsi24_lsl.py                      # default COM3
    python dsi24_lsl.py --port COM5          # different port
    python dsi24_lsl.py --ref A2             # override reference
"""

import argparse
import signal
import sys
import time

# ── Load DSI API from its install directory ─────────────────────────────────
DSI_API_DIR = r"C:\Users\chris\Desktop\Wearable Sensing\Software\Tools\DSI_API_v1.15.0_07192017"
sys.path.insert(0, DSI_API_DIR)

try:
    import DSI
except Exception as exc:
    print(f"[DSI24 LSL] ERROR: Cannot import DSI API from {DSI_API_DIR}")
    print(f"  → {exc}")
    print("  → Ensure DSI.py, DSI.h, and libDSI-Windows-x86_64.dll are present.")
    sys.exit(1)

import pylsl

# ── Constants ────────────────────────────────────────────────────────────────

DEFAULT_PORT = "COM3"
STREAM_NAME  = "DSI24"
STREAM_TYPE  = "EEG"
TARGET_HZ    = 300          # DSI-24 native sample rate

# Expected montage for a DSI-24 headset (23 EEG + 1 trigger = 24 channels).
# Actual labels are read from the headset at runtime.
EXPECTED_LABELS = [
    "P3", "C3", "F3", "Fz", "F4", "C4", "P4", "Cz", "Pz",
    "Fp1", "Fp2", "T3", "T5", "O1", "O2",
    "X3", "X2", "F7", "F8", "X1", "A2", "T6", "T4",
    "TRG",
]

# ── Graceful shutdown ────────────────────────────────────────────────────────

_running = True

def _sigint_handler(sig, frame):
    global _running
    print("\n[DSI24 LSL] Shutting down...")
    _running = False

signal.signal(signal.SIGINT,  _sigint_handler)
signal.signal(signal.SIGTERM, _sigint_handler)

# ── Globals set after connection ─────────────────────────────────────────────

_outlet       = None    # pylsl.StreamOutlet
_channel_list = []      # list of DSI.Channel objects
_sample_count = 0
_last_report  = 0.0

# ── DSI callbacks ────────────────────────────────────────────────────────────

@DSI.MessageCallback
def _message_cb(msg, lvl=0):
    """Forward DSI messages (battery, connection status) to console."""
    if lvl <= 3:
        text = DSI.IfStringThenNormalString(msg)
        print(f"  [DSI24] {text}")
    return 1

@DSI.SampleCallback
def _sample_cb(headset_ptr, packet_time, user_data):
    """Called at 300 Hz by the DSI driver during Idle()."""
    global _sample_count, _last_report

    if _outlet is None or not _channel_list:
        return

    sample = [ch.ReadBuffered() for ch in _channel_list]
    _outlet.push_sample(sample, pylsl.local_clock())
    _sample_count += 1

    # Status report every 5 s.
    now = time.time()
    if now - _last_report >= 5.0:
        hz = _sample_count / (now - _last_report)
        print(f"  [DSI24 LSL] {_sample_count:>6d} samples  {hz:5.1f} Hz")
        _sample_count = 0
        _last_report  = now

# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    global _outlet, _channel_list, _last_report

    parser = argparse.ArgumentParser(description="DSI-24 EEG → LSL bridge")
    parser.add_argument("--port", default=DEFAULT_PORT,
                        help=f"Bluetooth serial port (default {DEFAULT_PORT})")
    parser.add_argument("--ref", default="",
                        help="Reference source name (default: factory linked-ears)")
    args = parser.parse_args()

    # ── Connect to DSI-24 ────────────────────────────────────────────────────
    print(f"[DSI24 LSL] Connecting to DSI-24 on {args.port}...")
    h = DSI.Headset()
    h.SetMessageCallback(_message_cb)

    try:
        h.Connect(args.port)
    except DSI.DSIException as exc:
        print(f"[DSI24 LSL] ERROR: {exc}")
        print(f"  → Is the DSI-24 powered on and paired on {args.port}?")
        sys.exit(1)

    if args.ref:
        print(f"[DSI24 LSL] Setting reference to: {args.ref}")
        h.SetDefaultReference(args.ref, True)

    # ── Read channel montage from headset ────────────────────────────────────
    _channel_list = h.Channels()
    n_channels    = len(_channel_list)
    ch_labels     = [DSI.IfStringThenNormalString(ch.GetName()) for ch in _channel_list]

    sample_rate = 0.0
    try:
        sample_rate = h.GetSamplingRate()
    except Exception:
        sample_rate = TARGET_HZ

    if sample_rate <= 0:
        sample_rate = TARGET_HZ

    print(f"[DSI24 LSL] Headset connected: {n_channels} channels @ {sample_rate} Hz")
    print(f"[DSI24 LSL] Channels: {', '.join(ch_labels)}")

    # ── Create LSL outlet ────────────────────────────────────────────────────
    info = pylsl.StreamInfo(
        name           = STREAM_NAME,
        type           = STREAM_TYPE,
        channel_count  = n_channels,
        nominal_srate  = sample_rate,
        channel_format = pylsl.cf_float32,
        source_id      = "dsi24_eeg",
    )

    chns = info.desc().append_child("channels")
    for label in ch_labels:
        ch = chns.append_child("channel")
        ch.append_child_value("label", label)
        if label == "TRG":
            ch.append_child_value("unit", "integer")
            ch.append_child_value("type", "Trigger")
        else:
            ch.append_child_value("unit", "microvolts")
            ch.append_child_value("type", "EEG")

    # Add acquisition metadata.
    acq = info.desc().append_child("acquisition")
    acq.append_child_value("manufacturer", "Wearable Sensing")
    acq.append_child_value("model", "DSI-24")
    acq.append_child_value("reference", args.ref if args.ref else "factory (linked ears)")

    _outlet = pylsl.StreamOutlet(info)
    print(f"[DSI24 LSL] Outlet '{STREAM_NAME}' created  ({n_channels} ch @ {sample_rate} Hz)")

    # ── Start acquisition ────────────────────────────────────────────────────
    h.SetSampleCallback(_sample_cb, 0)
    h.StartDataAcquisition()
    print("[DSI24 LSL] Streaming to LSL... (Ctrl+C to stop)\n")

    _last_report     = time.time()
    battery_interval = 30.0      # query battery every 30 s
    last_battery     = time.time()

    while _running:
        try:
            h.Idle(1.0)
        except DSI.DSIException as exc:
            print(f"[DSI24 LSL] DSI error during Idle: {exc}")
            break
        except Exception:
            break

        # Battery status.
        now = time.time()
        if now - last_battery >= battery_interval:
            try:
                batt = DSI.IfStringThenNormalString(h.GetBatteryLevelString())
                print(f"  [DSI24 LSL] Battery: {batt}")
            except Exception:
                pass
            last_battery = now

    # ── Cleanup ──────────────────────────────────────────────────────────────
    print("[DSI24 LSL] Stopping data acquisition...")
    try:
        h.StopDataAcquisition()
    except Exception:
        pass
    try:
        h.Idle(0.5)
    except Exception:
        pass
    print("[DSI24 LSL] Stopped.")


if __name__ == "__main__":
    main()

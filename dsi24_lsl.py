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
import glob
import os
import signal
import sys
import time

# ── Load DSI API from its install directory ─────────────────────────────────
# Search order: DSI_API_DIR env var → common install locations → script dir
def _find_dsi_api() -> str:
    """Locate the DSI API directory automatically."""
    # 1. Explicit environment variable
    env = os.environ.get("DSI_API_DIR")
    if env and os.path.isfile(os.path.join(env, "DSI.py")):
        return env

    # 2. Common install locations (any user's Desktop or Program Files)
    search_patterns = [
        os.path.join(os.path.expanduser("~"), "Desktop", "Wearable Sensing", "**", "DSI_API*"),
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Wearable Sensing", "**", "DSI_API*"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Wearable Sensing", "**", "DSI_API*"),
    ]
    for pattern in search_patterns:
        for match in glob.glob(pattern, recursive=True):
            if os.path.isdir(match) and os.path.isfile(os.path.join(match, "DSI.py")):
                return match

    # 3. Same directory as this script
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.isfile(os.path.join(script_dir, "DSI.py")):
        return script_dir

    return ""

DSI_API_DIR = _find_dsi_api()
if not DSI_API_DIR:
    print("[DSI24 LSL] ERROR: Cannot find DSI API directory.")
    print("  → Set the DSI_API_DIR environment variable to the folder containing DSI.py,")
    print("    or place DSI.py / DSI.h / libDSI-Windows-x86_64.dll next to this script.")
    sys.exit(1)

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

STREAM_NAME  = "DSI24"
STREAM_TYPE  = "EEG"
TARGET_HZ    = 300          # DSI-24 native sample rate


def _find_dsi_com_port() -> str:
    """Auto-detect the Bluetooth serial COM port for the DSI-24 headset."""
    try:
        import winreg
        # Bluetooth COM ports are listed under this registry key
        bt_key = r"SYSTEM\CurrentControlSet\Enum\BTHENUM"
        ports = []
        # Scan for Bluetooth serial devices and collect their COM ports
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, bt_key) as key:
            for i in range(1024):
                try:
                    sub = winreg.EnumKey(key, i)
                except OSError:
                    break
                # Look for "Wearable Sensing" or "DSI" in the device description
                try:
                    with winreg.OpenKey(key, sub) as dev_key:
                        for j in range(1024):
                            try:
                                sub2 = winreg.EnumKey(dev_key, j)
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(dev_key, sub2) as inst_key:
                                    desc, _ = winreg.QueryValueEx(inst_key, "FriendlyName")
                                    if "DSI" in desc.upper() or "WEARABLE" in desc.upper():
                                        # Get the COM port from Device Parameters
                                        with winreg.OpenKey(inst_key, "Device Parameters") as dp:
                                            port, _ = winreg.QueryValueEx(dp, "PortName")
                                            ports.append(port)
                            except OSError:
                                continue
                except OSError:
                    continue
        if ports:
            return ports[0]
    except Exception:
        pass

    # Fallback: scan available COM ports and try to identify the DSI-24
    try:
        import serial.tools.list_ports
        for p in serial.tools.list_ports.comports():
            desc = (p.description or "").upper()
            mfr  = (p.manufacturer or "").upper()
            if any(kw in desc or kw in mfr for kw in ["DSI", "WEARABLE SENSING"]):
                return p.device
            # Bluetooth serial ports often show as "Standard Serial over Bluetooth"
            if "BLUETOOTH" in desc and p.device:
                return p.device
    except ImportError:
        pass

    return ""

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
    parser.add_argument("--port", default="",
                        help="Bluetooth serial port (e.g. COM3). Auto-detected if omitted.")
    parser.add_argument("--ref", default="",
                        help="Reference source name (default: factory linked-ears)")
    args = parser.parse_args()

    # Auto-detect COM port if not specified
    if not args.port:
        args.port = _find_dsi_com_port()
        if not args.port:
            print("[DSI24 LSL] ERROR: No Bluetooth serial port found.")
            print("  → Pair the DSI-24 headset in Windows Bluetooth settings,")
            print("    then either let auto-detection find it or specify --port COMx")
            sys.exit(1)
        print(f"[DSI24 LSL] Auto-detected DSI-24 on {args.port}")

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

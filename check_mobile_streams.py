"""
check_mobile_streams.py — Discover and verify mobile LSL streams.

Run this to verify that every mobile device (DSI-24, StretchSense,
Tobii Pro Glasses 3, Pupil Labs Neon) is visible before starting a
LabRecorder session.
"""

import pylsl
import sys


EXPECTED = [
    {
        "name":  "DSI24",
        "hint":  "Is the DSI-24 headset powered on and paired via Bluetooth?\n"
                 "           Check COM port in Device Manager (default COM3).\n"
                 "           Run: python dsi24_lsl.py --port COM3",
    },
    {
        "name":  "StretchSense",
        "hint":  "Is the StretchSense XR Game app running?\n"
                 "           Enable VMC output → destination 127.0.0.1:39539.\n"
                 "           Run: python stretchsense_lsl.py",
    },
    {
        "name":  "TobiiGlasses_Gaze",
        "hint":  "Are the Tobii Pro Glasses 3 powered on and on the same WiFi?\n"
                 "           Run: python tobii_glasses_lsl.py --address <IP>",
    },
    {
        "name":  "TobiiGlasses_IMU",
        "hint":  "The IMU stream comes from the same Tobii bridge as gaze.\n"
                 "           If gaze is present but IMU is missing, the glasses\n"
                 "           may not be streaming IMU data (check firmware).",
    },
    {
        "name":  "PupilNeon_Gaze",
        "hint":  "Is the Pupil Labs Neon powered on with Companion app running?\n"
                 "           Ensure the phone and PC are on the same WiFi network.\n"
                 "           Run: python pupil_neon_lsl.py  (or --ip <PHONE_IP>)",
    },
    {
        "name":  "PupilNeon_IMU",
        "hint":  "The IMU stream comes from the same Neon bridge as gaze.\n"
                 "           If gaze is present but IMU is missing, try restarting\n"
                 "           the Companion app or pass --no-imu to disable.",
    },
]


def main():
    print("=" * 60)
    print("  Mobile LSL Stream Checker")
    print("  Scanning the network for active streams...")
    print("=" * 60)

    streams = pylsl.resolve_streams(wait_time=5.0)

    if not streams:
        print("\n  [!] No LSL streams found.")
        print("      - Make sure all devices are powered on and streaming.")
        print("      - Check that Windows Firewall allows UDP port 16571.")
        print("      - Ensure all devices are on the same subnet.\n")
        sys.exit(1)

    print(f"\n  Found {len(streams)} stream(s):\n")
    print(f"  {'#':<4} {'Name':<25} {'Type':<15} {'Channels':<10} {'Rate (Hz)':<10} {'Host'}")
    print(f"  {'-'*4} {'-'*25} {'-'*15} {'-'*10} {'-'*10} {'-'*20}")

    for i, info in enumerate(streams, 1):
        print(
            f"  {i:<4} {info.name():<25} {info.type():<15} "
            f"{info.channel_count():<10} {info.nominal_srate():<10.1f} {info.hostname()}"
        )

    found_names = {info.name() for info in streams}

    print("\n" + "-" * 60)
    print("  Expected mobile stream check:\n")
    missing = []
    for entry in EXPECTED:
        name = entry["name"]
        ok   = any(name.lower() in f.lower() for f in found_names)
        symbol = "[+]" if ok else "[!]"
        status = "OK" if ok else "MISSING"
        print(f"    {symbol} {name}: {status}")
        if not ok:
            missing.append(entry)

    if missing:
        print(f"\n  WARNING: {len(missing)} expected stream(s) not found.\n")
        print("  Troubleshooting:")
        for entry in missing:
            print(f"\n    {entry['name']}:")
            for line in entry["hint"].split("\n"):
                print(f"      {line.strip()}")
        print()
    else:
        print("\n  All expected mobile streams found! Ready to record.\n")

    print("=" * 60)


if __name__ == "__main__":
    main()

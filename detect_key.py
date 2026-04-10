#!/usr/bin/env python3
"""Press any key to see its evdev name and code. Auto-stops after 15 seconds."""
import evdev, select
from evdev import ecodes

devs = []
for path in evdev.list_devices():
    dev = evdev.InputDevice(path)
    caps = dev.capabilities(verbose=False)
    if ecodes.EV_KEY in caps and ecodes.KEY_A in caps.get(ecodes.EV_KEY, []):
        devs.append(dev)
        print(f"Listening: {dev.path} ({dev.name})")
    else:
        dev.close()

print("\nPress keys now. Stops after 15 seconds of no input.\n")

while True:
    r, _, _ = select.select([d.fd for d in devs], [], [], 15)
    if not r:
        print("\nDone.")
        break
    for dev in devs:
        if dev.fd in r:
            for event in dev.read():
                if event.type == ecodes.EV_KEY and event.value == 1:
                    name = ecodes.KEY.get(event.code, f"UNKNOWN_{event.code}")
                    print(f"  {name} (code {event.code})")

for d in devs:
    d.close()

"""Run python -m examples.packets /path/to/bundle.zip from the repository root."""

import argparse
import json
import struct
from collections import Counter
from dataclasses import replace
from zipfile import ZipFile

from dt_v2x.packets import motion_payload, simulate
from dt_v2x.radio import Radio, Traffic


def payload(car, time_ms):
    """Send speed and heading on the first link and telemetry on the others."""
    if car["id"] == 0:
        return struct.pack(">Qff", time_ms, car["speed"], car["heading"])
    return motion_payload(car, time_ms)


def consume(row, packet, received):
    if row["frame_ms"] == 0 and packet.vehicle == 0:
        print("Station", row["bs"], "received", received, "status", row["status"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle")
    args = parser.parse_args()
    with ZipFile(args.bundle) as archive:
        replay = json.loads(archive.read("replay.json"))

    # Keep the traced geometry and carrier. Change only the packet settings.
    base = Radio.from_dict(replay["radio"])
    for shared in (False, True):
        radio = replace(
            base,
            traffic=Traffic(),
            vehicles={
                0: Traffic(resource=0, bits_per_symbol=4),
                1: Traffic(resource=0 if shared else 1, every_n_frames=2),
            },
        )
        print("Shared resource" if shared else "Separate resources")
        rows = simulate(replay, radio, payload_fn=payload, on_receive=consume)
        print(dict(Counter(row["status"] for row in rows)))


if __name__ == "__main__":
    main()

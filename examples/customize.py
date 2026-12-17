"""Run python -m examples.customize path/to/bundle.zip to reuse traced channels."""

import argparse
import csv
import json
import struct
import sys
from dataclasses import replace
from zipfile import ZipFile

from dt_v2x.packets import build_packet, simulate
from dt_v2x.resources import frequency_band, resource_block


def packet_fn(car, time_ms, profile):
    """Choose bytes, power and constellation independently for each vehicle."""
    vehicle = car["id"]
    if vehicle == 0:
        payload = struct.pack(">Qdd", time_ms, car["lat"], car["lon"])
        settings = replace(profile, bits_per_symbol=4, power_dbm=18)
    else:
        payload = struct.pack(">IQff", vehicle, time_ms, car["speed"], car["heading"])
        settings = replace(profile, bits_per_symbol=2, power_dbm=14)
    return build_packet(vehicle, payload, settings)


def resource_fn(car, time_ms, radio):
    """Use a central band, a hopping band, and separate blocks for other cars."""
    if car["id"] == 0:
        return frequency_band(radio, radio.frequency_hz, 24 * radio.spacing_hz)
    if car["id"] == 1:
        offset = 12 if (time_ms // 500) % 2 == 0 else 32
        return range(offset - 12, offset + 12)
    return resource_block(radio, car["id"] + 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle")
    args = parser.parse_args()
    with ZipFile(args.bundle) as archive:
        replay = json.loads(archive.read("replay.json"))
    writer = None
    for row in simulate(replay, packet_fn=packet_fn, resource_fn=resource_fn):
        if writer is None:
            writer = csv.DictWriter(sys.stdout, fieldnames=list(row))
            writer.writeheader()
        writer.writerow(row)


if __name__ == "__main__":
    main()

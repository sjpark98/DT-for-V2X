"""Deterministic, synthetic offline example. No field data or real map in this fixture."""

import csv
import xml.etree.ElementTree as ET

from .records import FIELDS, scale


def example(folder):
    folder.mkdir(exist_ok=True, parents=True)
    lat, lon = 38.924, -77.237
    my, mx = scale(lat)

    def ll(x, y):
        return (lat + y / my, lon + x / mx)

    root = ET.Element("osm", version="0.6", generator="DT-for-V2X synthetic")
    s, w = ll(-600, -600)
    n, e = ll(600, 600)
    ET.SubElement(root, "bounds", minlat=str(s), minlon=str(w), maxlat=str(n), maxlon=str(e))

    def way(points, **tags):
        ids = []
        for x, y in points:
            a, b = ll(x, y)
            key = str(len(root))
            ids.append(key)
            ET.SubElement(root, "node", id=key, lat=str(a), lon=str(b))
        if "building" in tags:
            ids.append(ids[0])
        line = ET.SubElement(root, "way", id=str(len(root)))
        for key in ids:
            ET.SubElement(line, "nd", ref=key)
        for k, v in tags.items():
            ET.SubElement(line, "tag", k=k, v=str(v))

    for i in (-360, -180, 0, 180, 360):
        way([(-590, i), (590, i)], highway="primary", width=14)
        way([(i, -590), (i, 590)], highway="secondary", width=12)
    for i in range(-3, 3):
        for j in range(-3, 3):
            for k in range(2):
                x = i * 180 + 24 + k * 78
                y = j * 180 + 28
                way(
                    [(x, y), (x + 51, y), (x + 51, y + 95), (x, y + 95)],
                    building="yes",
                    height=14 + (i + j + k) % 4 * 6,
                )
    osm = folder / "synthetic.osm"
    ET.ElementTree(root).write(osm, encoding="utf-8")
    csv_path = folder / "synthetic.csv"
    with csv_path.open("w", newline="") as f:
        out = csv.writer(f)
        out.writerow(FIELDS)
        for i in range(301):
            for j in range(8):
                x = -234 + 13 * i / 10 + j % 3 * 49
                y = (j % 3 - 1) * 180 - 3
                if j % 2:
                    x = -x
                    y = -y
                a, b = ll(*((x, y) if j < 4 else (-y, x)))
                out.writerow(
                    [
                        j,
                        1700000000000 + 100 * i,
                        a,
                        b,
                        (90 + 180 * (j % 2) if j < 4 else 180 * (j % 2)),
                        13,
                    ]
                )
    return csv_path, osm

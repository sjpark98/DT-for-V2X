"""Shared browser and Python workflow. Keep map construction separate from radio replay."""

import secrets
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .demo import example
from .geometry import bake, osm_bounds, overview
from .radio import Radio
from .records import MAX_AGE, catalog, distance, envelope, inside, load_records, windows
from .trace import archive, trace


class Project:
    def __init__(
        self, root, data=None, osm=None, tiles=None, terrain=False, samples=100000, radio=None
    ):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.tiles = tiles or self.root / "terrain"
        self.demo = data is None
        if self.demo:
            if osm or terrain:
                raise ValueError("Supply --bsm to use a real map or SRTM terrain.")
            data, osm = example(self.root / "demo")
        self.osm = Path(osm) if osm else None
        self.radio = radio or Radio()
        self.samples = samples
        self.coverage = osm_bounds(self.osm) if self.osm else None
        self.data = load_records(Path(data))
        self.info = dict(
            **catalog(self.data, self.coverage),
            synthetic=self.demo,
            online=not osm,
            terrain=terrain,
            samples=samples,
            frequency_hz=self.radio.frequency_hz,
            plan=overview(self.osm) if self.osm else None,
        )
        self.current = None
        self.last_run = None
        self.recording = None

    def prepare(self, center, radius, terrain=None):
        radius = float(radius)
        b = envelope(center, radius, self.coverage)
        center = list(map(float, center))
        if terrain is None:
            terrain = self.info["terrain"]
        if self.demo and terrain:
            raise ValueError("Terrain is disabled for the synthetic demo.")
        nearby = inside(self.data, b)
        d = nearby[distance(center, nearby.lat_deg.to_numpy(), nearby.lon_deg.to_numpy()) <= radius]
        if d.empty:
            raise ValueError("No BSMs inside this circle. Include part of the track.")
        choices = [int(d.timestamp.iloc[index]) for index in windows(d)]
        points = d[["lat_deg", "lon_deg"]].drop_duplicates().values
        key = secrets.token_hex(10)
        folder = self.root / key / "scene"
        folder.mkdir(parents=True)
        try:
            site_map = bake(
                folder,
                b,
                self.osm,
                self.coverage,
                terrain,
                self.tiles,
                points,
                center,
                radius,
                self.radio,
            )
        except Exception:
            shutil.rmtree(folder.parent)
            raise
        self.current = key
        self.last_run = None
        self.folder = folder
        self.map = site_map
        self.meta = dict(
            bounds=b,
            center=center,
            radius_m=radius,
            projection_origin=[site_map.proj.lat0, site_map.proj.lon0],
            terrain=terrain,
            synthetic=self.demo,
            recording=self.recording,
        )
        self.mask = np.zeros(len(self.data), dtype=bool)
        self.mask[d.index] = True
        return dict(
            **self.meta,
            key=key,
            windows=choices,
            count=len(d),
            senders=int(d.sender_id.nunique()),
            overlay=site_map.overlay,
            meshes=site_map.meshes,
            points=points[:: max(1, int(np.ceil(len(points) / 12000)))].tolist(),
        )

    def stations(self, key, count=1, manual=None, seed=None):
        if not self.current or key != self.current:
            raise ValueError("This selection is stale. Build the selected area again.")
        if seed is None:
            seed = secrets.randbits(32)
        if type(seed) is not int:
            raise ValueError("Use an integer placement seed.")
        return dict(sites=self.map.choose(count, manual, seed), placement_seed=seed)

    def run(
        self,
        key,
        start,
        seconds=5,
        count=1,
        manual=None,
        seed=None,
        vehicles=5,
        payload_fn=None,
        on_receive=None,
        packet_fn=None,
        resource_fn=None,
    ):
        if type(seconds) is not int or not 1 <= seconds <= 60:
            raise ValueError("Choose 1 to 60 seconds.")
        if type(vehicles) is not int or not 1 <= vehicles <= self.info["senders"]:
            raise ValueError(
                f"Choose between 1 and {self.info['senders']} vehicles from this recording."
            )
        if type(start) is not int or not 0 <= start <= 253402300799999:
            raise ValueError("Choose a start time in Unix milliseconds.")
        placement = self.stations(key, count, manual, seed)
        # Include outer fixes so that leaving the area invalidates a previous observation.
        d = self.data
        i, j = d.timestamp.searchsorted([start - MAX_AGE, start + seconds * 1000 + 1])
        result = trace(
            self.map,
            placement["sites"],
            d.iloc[i:j].assign(in_area=self.mask[i:j]),
            start,
            seconds,
            self.samples,
            vehicles,
            self.radio,
        )
        result.update(self.meta, placement_seed=placement["placement_seed"])
        from .packets import simulate

        result["custom_hooks"] = [
            name
            for name, fn in (
                ("packet_fn", packet_fn),
                ("resource_fn", resource_fn),
                ("payload_fn", payload_fn),
            )
            if fn is not None
        ]
        packets = list(
            simulate(
                result,
                payload_fn=payload_fn,
                on_receive=on_receive,
                packet_fn=packet_fn,
                resource_fn=resource_fn,
            )
        )
        n = [len(f["cars"]) for f in result["frames"]]
        result["summary"] = dict(
            min_active=min(n),
            max_active=max(n),
            tx=len({(r["frame_ms"], r["vehicle"]) for r in packets}),
            links=len(packets),
            status=dict(Counter(r["status"] for r in packets)),
        )
        # Publish each completed run atomically. A failed export leaves the last good one intact.
        runs = self.root / "runs"
        runs.mkdir(exist_ok=True)
        name = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ-") + secrets.token_hex(4)
        with TemporaryDirectory(dir=runs, prefix=".building-") as tmp:
            temp = Path(tmp)
            output = temp / "output"
            output.mkdir()
            archive(self.folder, output, result, packets)
            output.rename(runs / name)
            marker = temp / "latest.txt"
            marker.write_text(name + "\n")
            marker.replace(self.root / "latest.txt")
        self.last_run = runs / name
        result["server_path"] = str(self.last_run)
        print("Saved run", self.last_run, flush=True)
        return result

"""Read a saved run with NumPy, or restore its radios and solve paths with Sionna RT.

This file is also copied into each run. It has no imports from DT for V2X.
"""

from __future__ import annotations

import argparse
import json
import math
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import numpy as np


def latest_run(root="outputs"):
    """Resolve the newest complete run, including on a shared filesystem."""
    root = Path(root).expanduser().resolve()
    name = (root / "latest.txt").read_text().strip()
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError("Invalid run name in latest.txt.")
    return root / "runs" / name


def read_replay(source):
    """Accept a run folder, replay.json, bundle.zip or an already loaded dict."""
    if isinstance(source, dict):
        return source
    path = Path(source).expanduser()
    if path.is_dir():
        path = path / "replay.json"
    if path.suffix.lower() == ".zip":
        try:
            with ZipFile(path) as archive:
                return json.loads(archive.read("replay.json"))
        except BadZipFile as exc:
            raise ValueError("Invalid run archive.") from exc
    return json.loads(path.read_text())


def _frame(replay, frame_ms):
    for frame in replay["frames"]:
        if frame["ms"] == frame_ms:
            return frame
    raise ValueError(f"No snapshot at {frame_ms} ms. Use an existing frame offset.")


@dataclass
class Channel:
    """Sparse absolute-delay CIR. Coefficients already include carrier phase."""

    a: np.ndarray
    delay_s: np.ndarray
    doppler_hz: np.ndarray
    carrier_hz: float

    @classmethod
    def from_rays(cls, rays, carrier_hz):
        ordered = sorted(rays, key=lambda ray: ray["delay_ns"])
        return cls(
            np.array([complex(r["real"], r["imag"]) for r in ordered], dtype=complex),
            np.array([r["delay_ns"] for r in ordered]) * 1e-9,
            np.array([r["doppler_hz"] for r in ordered]),
            carrier_hz,
        )

    def cfr(self, offsets_hz, dt_s=0.0):
        """Evaluate H at frequency offsets relative to the carrier, at a local time offset."""
        taps = self.a * np.exp(2j * np.pi * self.doppler_hz * dt_s)
        return np.exp(-2j * np.pi * np.asarray(offsets_hz)[..., None] * self.delay_s) @ taps

    @property
    def rms_delay_ns(self):
        weights = np.abs(self.a) ** 2
        if not weights.sum():
            return None
        t = self.delay_s * 1e9
        mean = np.average(t, weights=weights)
        return float(np.sqrt(np.average((t - mean) ** 2, weights=weights)))

    def gain_db(self, offsets_hz=0.0):
        """Coherent multipath gain, averaged in linear power across the requested tones."""
        power = np.mean(np.abs(self.cfr(offsets_hz)) ** 2)
        return float(10 * np.log10(power)) if power > 0 else -math.inf

    def rx_dbm(self, tx_dbm, offsets_hz=0.0):
        """Desired power for equal transmit power per tone, without noise or interference."""
        return tx_dbm + self.gain_db(offsets_hz)


def get_channel(source, vehicle=0, bs=0, frame_ms=0):
    """Read one link without ray tracing. An observed vehicle can have zero paths."""
    replay = read_replay(source)
    frame = _frame(replay, frame_ms)
    if not any(s["id"] == bs for s in replay["sites"]):
        raise ValueError(f"Unknown station ID {bs}. Station IDs start at zero.")
    if not any(c["id"] == vehicle for c in frame["cars"]):
        raise ValueError(f"Vehicle {vehicle} has no valid fix at {frame_ms} ms.")
    rays = [r for r in frame["rays"] if r["id"] == vehicle and r["bs"] == bs]
    return Channel.from_rays(rays, replay["radio"]["frequency_hz"])


def link_metrics(replay):
    """One row for every observable vehicle-station pair, including blocked links."""
    for frame in replay["frames"]:
        grouped = {}
        for ray in frame["rays"]:
            grouped.setdefault((ray["id"], ray["bs"]), []).append(ray)
        for car in frame["cars"]:
            for site in replay["sites"]:
                key = car["id"], site["id"]
                rays = grouped.get(key, [])
                ch = Channel.from_rays(rays, replay["radio"]["frequency_hz"])
                yield dict(
                    frame_ms=frame["ms"],
                    vehicle=car["id"],
                    bs=site["id"],
                    distance_m=math.dist(car["xyz"], site["xyz"]),
                    paths=len(rays),
                    los=any(not r["bounce"] for r in rays),
                    carrier_gain_db=ch.gain_db() if rays else None,
                    first_delay_ns=ch.delay_s[0] * 1e9 if rays else None,
                    rms_delay_ns=ch.rms_delay_ns,
                    max_abs_doppler_hz=float(np.max(abs(ch.doppler_hz))) if rays else None,
                )


@contextmanager
def _scene_xml(source):
    path = Path(source).expanduser().resolve()
    if path.suffix.lower() != ".zip":
        folder = path if path.is_dir() else path.parent
        if not (folder / "scene.xml").exists():
            folder = folder / "scene"
        yield folder / "scene.xml"
        return
    with TemporaryDirectory() as work, ZipFile(path) as archive:
        # Only restore the static scene and flat mesh directory.
        for name in archive.namelist():
            if name == "scene.xml" or (
                Path(name).parent == Path("meshes") and name.endswith(".ply")
            ):
                archive.extract(name, work)
        yield Path(work) / "scene.xml"


def load_snapshot(source, frame_ms=0, *, vehicle=None, bs=None, uplink=True):
    """Return a native Sionna Scene for one saved snapshot, with sites and moving radios."""
    import mitsuba as mi

    if not mi.variant():
        mi.set_variant("llvm_ad_mono_polarized")
    from sionna.rt import PlanarArray, Receiver, Transmitter, load_scene

    replay = read_replay(source)
    frame = _frame(replay, frame_ms)
    sites = [s for s in replay["sites"] if bs is None or s["id"] == bs]
    cars = [c for c in frame["cars"] if vehicle is None or c["id"] == vehicle]
    if not sites or not cars:
        raise ValueError("No matching stations or active vehicles at this time.")
    with _scene_xml(source) as xml:
        scene = load_scene(str(xml), merge_shapes=False)
    scene.frequency = replay["radio"]["frequency_hz"]
    scene.tx_array = PlanarArray(
        num_rows=1,
        num_cols=1,
        vertical_spacing=0.5,
        horizontal_spacing=0.5,
        pattern="iso",
        polarization="V",
    )
    scene.rx_array = scene.tx_array
    station, car_type = (Receiver, Transmitter) if uplink else (Transmitter, Receiver)
    for s in sites:
        scene.add(station(name=f"bs_{s['id']}", position=s["xyz"]))
    for c in cars:
        angle = math.radians(c["heading"])
        velocity = [c["speed"] * math.sin(angle), c["speed"] * math.cos(angle), 0.0]
        scene.add(car_type(name=f"vehicle_{c['id']}", position=c["xyz"], velocity=velocity))
    return scene


def trace_snapshot(source, frame_ms=0, *, vehicle=None, bs=None, uplink=False):
    """Return the native Scene and Paths, using the saved radio settings."""
    scene = load_snapshot(source, frame_ms, vehicle=vehicle, bs=bs, uplink=uplink)
    from sionna.rt import PathSolver

    replay = read_replay(source)
    paths = PathSolver()(scene, samples_per_src=replay["samples_per_src"], **replay["options"])
    return scene, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    here = Path(__file__).resolve().parent
    parser.add_argument(
        "source",
        nargs="?",
        help="Run folder or bundle.zip. Defaults to this run or the latest local run.",
    )
    parser.add_argument("--vehicle", type=int, default=0)
    parser.add_argument("--bs", type=int, default=0)
    parser.add_argument("--frame-ms", type=int, default=0)
    parser.add_argument(
        "--trace",
        action="store_true",
        help="Recompute the selected link in the same direction as the app.",
    )
    args = parser.parse_args()
    source = args.source or (here if (here / "replay.json").exists() else latest_run())
    link = dict(frame_ms=args.frame_ms, vehicle=args.vehicle, bs=args.bs)
    ch = get_channel(source, **link)
    print("Saved paths", len(ch.a))
    print("Complex gains", ch.a)
    print("Delay (ns)", ch.delay_s * 1e9)
    print("Doppler (Hz)", ch.doppler_hz)
    print("RMS delay spread (ns)", ch.rms_delay_ns)
    print("Carrier gain (dB)", ch.gain_db())
    if args.trace:
        scene, paths = trace_snapshot(source, **link)
        a, tau = paths.cir(normalize_delays=False, out_type="numpy")
        print("Transmitters", list(scene.transmitters), "receivers", list(scene.receivers))
        print("New CIR gains", a.flatten())
        print("New absolute delay (s)", tau.flatten())


if __name__ == "__main__":
    main()

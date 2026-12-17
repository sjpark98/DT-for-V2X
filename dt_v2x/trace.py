"""Sionna RT replay. Solve from each fixed station by propagation reciprocity."""

import csv
import json
import math
import shutil
from dataclasses import asdict
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np

from .channel import link_metrics
from .geometry import CREDIT, scenebaker
from .records import MAX_AGE, STEP, replay


def solve_batch(scene, solver, devices, samples, options, site):
    """One receiver per time/fix pair. Solver arrays are indexed in this order."""
    from sionna.rt import Receiver

    names = []
    try:
        for j, (frame, car) in enumerate(devices):
            angle = math.radians(car["heading"])
            velocity = [car["speed"] * math.sin(angle), car["speed"] * math.cos(angle), 0.0]
            name = f"vehicle{j}"
            scene.add(Receiver(name=name, position=car["xyz"], velocity=velocity))
            names.append(name)
        paths = solver(scene, samples_per_src=samples, **options)
        gain, tau = paths.cir(normalize_delays=False, out_type="numpy")
        if not tau.size:
            return
        n = len(names)
        tau = tau.reshape(n, -1)
        gain = gain.reshape(n, -1)
        shift = np.asarray(paths.doppler).reshape(n, -1)
        # RT may retain a padded interaction axis even for line-of-sight-only solves.
        depth = np.asarray(paths.interactions).size // tau.size
        vertices = np.asarray(paths.vertices).reshape(depth, n, tau.shape[1], 3)
        kinds = np.asarray(paths.interactions).reshape(depth, n, tau.shape[1])
        bs = np.array(scene.transmitters["site"].position).reshape(3)
        for i, (frame, car) in enumerate(devices):
            for k in np.flatnonzero((tau[i] >= 0) & (np.abs(gain[i]) > 0)):
                verts = vertices[:, i, k][kinds[:, i, k] != 0]
                pts = np.vstack([bs, verts, car["xyz"]])
                length = np.linalg.norm(np.diff(pts, axis=0), axis=1).sum()
                if not np.isfinite(length) or abs(length - 299792458 * float(tau[i, k])) > 0.2:
                    raise RuntimeError("Ray geometry and delay are inconsistent.")
                frame["rays"].append(
                    dict(
                        id=car["id"],
                        bs=site["id"],
                        bounce=verts.tolist(),
                        delay_ns=float(tau[i, k]) * 1e9,
                        doppler_hz=float(shift[i, k]),
                        real=float(gain[i, k].real),
                        imag=float(gain[i, k].imag),
                    )
                )
    finally:
        for name in names:
            scene.remove(name)


def trace(site_map, sites, data, start, seconds, samples, vehicles, radio):
    from sionna.rt import PathSolver, PlanarArray, Transmitter

    options = dict(
        max_depth=radio.max_depth,
        los=True,
        specular_reflection=radio.max_depth > 0,
        diffuse_reflection=False,
        refraction=False,
        seed=radio.seed,
    )
    slots = replay(data, start, seconds, vehicles)
    frames = []
    devices = []
    scene = site_map.scene
    count_skipped = 0
    for i, slot in enumerate(slots):
        frame = dict(ms=i * STEP, cars=[], rays=[])
        for car in slot:
            x, y = site_map.proj.project(car["lat"], car["lon"])
            z = scenebaker.height(scene, x, y)
            if z is None or not math.isfinite(z) or scenebaker.occupied(scene, x, y):
                count_skipped += 1
                continue
            car["xyz"] = [x, y, z + radio.vehicle_height_m]
            frame["cars"].append(car)
            devices.append((frame, car))
        frames.append(frame)
    if not devices:
        raise ValueError("No valid vehicle sites. Change the time or area.")
    scene.tx_array = PlanarArray(
        num_rows=1,
        num_cols=1,
        vertical_spacing=0.5,
        horizontal_spacing=0.5,
        pattern="iso",
        polarization="V",
    )
    scene.rx_array = scene.tx_array
    solver = PathSolver()
    for site in sites:
        scene.add(Transmitter(name="site", position=site["xyz"]))
        try:
            for j in range(0, len(devices), 64):
                solve_batch(scene, solver, devices[j : j + 64], samples, options, site)
        finally:
            scene.remove("site")
    return dict(
        sites=sites,
        vehicles=vehicles,
        start_ms=start,
        step_ms=STEP,
        max_age_ms=MAX_AGE,
        frames=frames,
        samples_per_src=samples,
        options=options,
        radio=asdict(radio),
        skipped=count_skipped,
    )


def archive(folder, root, result, packets):
    """Write a portable scene.xml and a channel table with per-frame geometry."""
    shutil.copyfile(folder / "scene.xml", root / "scene.xml")
    shutil.copytree(folder / "meshes", root / "meshes")
    shutil.copyfile(Path(__file__).with_name("channel.py"), root / "channel.py")
    with (root / "links.csv").open("w", newline="") as fd:
        metrics = iter(link_metrics(result))
        first = next(metrics)
        table = csv.DictWriter(fd, fieldnames=list(first))
        table.writeheader()
        table.writerow(first)
        table.writerows(metrics)
    payload = {**result, "scenebaker": CREDIT}
    with (root / "packets.csv").open("w", newline="") as fd:
        if packets:
            wr = csv.DictWriter(fd, fieldnames=list(packets[0]))
            wr.writeheader()
            wr.writerows(packets)
    (root / "replay.json").write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False))
    with (root / "paths.csv").open("w", newline="") as fd:
        wr = csv.writer(fd)
        wr.writerow(
            [
                "frame_ms",
                "vehicle",
                "bs",
                "reflections",
                "delay_ns",
                "doppler_hz",
                "gain_real",
                "gain_imag",
            ]
        )
        for frame in result["frames"]:
            for ray in frame["rays"]:
                wr.writerow(
                    [
                        frame["ms"],
                        ray["id"],
                        ray["bs"],
                        len(ray["bounce"]),
                        ray["delay_ns"],
                        ray["doppler_hz"],
                        ray["real"],
                        ray["imag"],
                    ]
                )
    note = (
        "Synthetic example"
        if result["synthetic"]
        else "Base map © OpenStreetMap contributors, https://www.openstreetmap.org/copyright (ODbL)"
    )
    if result.get("recording"):
        from .starter import AMCD_CREDIT

        note += "\n" + AMCD_CREDIT
    if result["terrain"]:
        note += "\nSRTM terrain via AWS Terrain Tiles"
    (root / "SOURCES.txt").write_text(
        note
        + "\n"
        + CREDIT["title"]
        + "\nHyeonsu Lyu, Minwoo Kim, Sojeong Park and Hyun Jong Yang (2026)\n"
        + CREDIT["paper"]
        + "\n"
        + CREDIT["source"]
        + "/tree/"
        + CREDIT["revision"]
        + "\nSionna RT 2.2.0, https://github.com/NVlabs/sionna-rt\n"
        + "Sionna PHY 2.1.0, https://github.com/NVlabs/sionna\n"
        + "Coordinates are in SceneBaker meters (east, north, up). Paths run from BS to vehicle by reciprocity.\n"
    )
    with ZipFile(root / "bundle.zip", "w", compression=ZIP_DEFLATED) as z:
        for file in sorted(root.rglob("*")):
            if file.is_file() and file.name != "bundle.zip":
                z.write(file, file.relative_to(root))

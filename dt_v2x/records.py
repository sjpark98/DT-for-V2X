"""Input contract, spatial summaries and causal BSM replay."""

import math
from pathlib import Path

import numpy as np
import pandas as pd

RAW = {
    "OBU ID": "sender_id",
    "Time Received": "timestamp",
    "Latitude": "lat_deg",
    "Longitude": "lon_deg",
    "Heading": "heading_deg",
    "Speed": "speed_mps",
}
FIELDS = list(RAW.values())
STEP = 100
MAX_AGE = 150


def load_records(path: Path):
    if path.suffix.lower() == ".parquet":
        d = pd.read_parquet(path, columns=FIELDS)
    else:
        d = pd.read_csv(
            path,
            usecols=lambda col: col in RAW or col in FIELDS,
            dtype={"OBU ID": str, "sender_id": str},
        ).rename(columns=RAW)
    if not set(FIELDS) <= set(d) or not d.columns.is_unique:
        raise ValueError("Supply the AMCD CSV columns or all six normalized columns. See README.")
    d = d[FIELDS].copy()
    for key in FIELDS[1:]:
        d[key] = pd.to_numeric(d[key], errors="coerce")
    d = d.dropna()
    d = d[
        d.lat_deg.between(-85, 85)
        & d.lon_deg.between(-180, 180)
        & d.speed_mps.between(0, 160)
        & d.heading_deg.between(0, 360)
        & d.timestamp.between(0, 253402300799999)
        & (d.timestamp % 1 == 0)
        & d.sender_id.astype("string").str.strip().ne("")
    ]
    if d.empty:
        raise ValueError("No valid BSM fixes in input")
    d = d.drop_duplicates(["sender_id", "timestamp"], keep="last").sort_values("timestamp").copy()
    d["timestamp"] = d.timestamp.astype("int64")
    d["sender_id"] = pd.factorize(d.sender_id)[0]
    return d.reset_index(drop=True)


def scale(lat):
    return 111320.0, 111320.0 * math.cos(math.radians(lat))


def inside(d, b):
    s, w, n, e = b
    return d[d.lat_deg.between(s, n) & d.lon_deg.between(w, e)]


def distance(center, lat, lon):
    """Great-circle distance in meters on the sphere used by SceneBaker."""
    a, b = center
    h = (
        np.sin(np.radians((lat - a) / 2)) ** 2
        + np.cos(np.radians(lat))
        * math.cos(math.radians(a))
        * np.sin(np.radians((lon - b) / 2)) ** 2
    )
    return 2 * 6378137 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


def envelope(center, radius, coverage=None):
    if not isinstance(center, (list, tuple)) or len(center) != 2:
        raise ValueError("Enter center latitude and longitude.")
    lat, lon = map(float, center)
    if not (-85 < lat < 85 and -180 < lon < 180 and 25 <= radius <= 1000):
        raise ValueError("Check coordinates and select a radius of 25 to 1,000 m.")
    theta = radius / 6378137
    dy = math.degrees(theta)
    dx = math.degrees(math.asin(math.sin(theta) / math.cos(math.radians(lat))))
    return validate_bounds([lat - dy, lon - dx, lat + dy, lon + dx], coverage)


def validate_bounds(bounds, coverage=None):
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        raise ValueError("Expected south, west, north, east.")
    b = tuple(map(float, bounds))
    s, w, n, e = b
    if not (-85 < s < n < 85 and -180 < w < e < 180):
        raise ValueError("Invalid geographic bounds.")
    my, mx = scale((n + s) * 0.5)
    if not (49 <= (n - s) * my <= 2001 and 49 <= (e - w) * mx <= 2001):
        raise ValueError("Choose a radius from 25 to 1,000 m.")
    if coverage is not None:
        S, W, N, E = coverage
        if s < S or w < W or n > N or e > E:
            raise ValueError("Selection exceeds the local OSM extract.")
    return b


def catalog(d, coverage=None):
    """Suggest dense regions, keeping other positions selectable on the overview."""
    view = inside(d, coverage) if coverage else d
    if view.empty:
        raise ValueError("No BSMs inside this OSM extract.")
    sy, sx = scale(float(view.lat_deg.median()))
    coord = view[["lat_deg", "lon_deg"]].to_numpy()
    grid = np.floor(coord * [sy, sx] / 650).astype("int64")
    cells, counts = np.unique(grid, axis=0, return_counts=True)
    regions = []
    for index in np.argsort(-counts)[:80]:
        lat, lon = (cells[index] + 0.5) * 650 / [sy, sx]
        ys, xs = scale(lat)
        b = [lat - 400 / ys, lon - 400 / xs, lat + 400 / ys, lon + 400 / xs]
        if coverage:
            b = [
                max(coverage[0], b[0]),
                max(coverage[1], b[1]),
                min(coverage[2], b[2]),
                min(coverage[3], b[3]),
            ]
        try:
            validate_bounds(b)
        except ValueError:
            continue
        # Use a real fix near this cell's center. Limit suggestions at the map boundary.
        in_cell = (grid == cells[index]).all(axis=1)
        fixes = coord[in_cell]
        center = fixes[np.argmin(np.sum(((fixes - [lat, lon]) * [ys, xs]) ** 2, axis=1))].tolist()
        radius = 400
        if coverage:
            S, W, N, E = coverage
            radius = min(radius, int(min((N - S) * ys, (E - W) * xs) / 2) - 2)
            if radius < 25:
                continue
            center[0] = min(N - (radius + 1) / ys, max(S + (radius + 1) / ys, center[0]))
            xs = scale(center[0])[1]
            center[1] = min(E - (radius + 1) / xs, max(W + (radius + 1) / xs, center[1]))
        regions.append({"center": center, "radius": radius, "count": int(counts[index])})
    if not regions:
        raise ValueError("The OSM extent is too small for a region.")
    points = view.drop_duplicates(["lat_deg", "lon_deg"])
    return dict(
        count=len(view),
        senders=int(view.sender_id.nunique()),
        coverage=coverage,
        regions=regions,
        points=points.iloc[:: max(1, math.ceil(len(points) / 45000))][["lat_deg", "lon_deg"]]
        .round(7)
        .values.tolist(),
    )


def windows(d):
    # Prefer seconds with simultaneous motion. Offer a time in each part of the recording.
    per = d.groupby([d.timestamp // 1000, "sender_id"]).speed_mps.agg(["size", "mean"])
    scores = (
        (per["size"].clip(upper=10) * (1 + per["mean"].clip(upper=20) / 10)).groupby(level=0).sum()
    )
    # Prefer a full multi-vehicle window over a busy instant.
    ahead = pd.concat(
        [scores.reindex(scores.index + offset).set_axis(scores.index) for offset in range(6)],
        axis=1,
    )
    scores = scores + ahead.fillna(0).sum(axis=1)
    ids = [int(scores.idxmax())]
    for ix in np.array_split(np.arange(len(scores)), min(20, len(scores))):
        i = int(scores.iloc[ix].idxmax())
        if i not in ids:
            ids.append(i)
    return [int(d.timestamp.searchsorted(i * 1000)) for i in ids]


def replay(d, start, seconds, vehicles):
    """Last BSM at or before each frame. Never carry an out-of-bounds fix across re-entry."""
    times = np.arange(start, start + seconds * 1000 + 1, STEP, dtype="int64")
    sub = d[d.timestamp.between(start - MAX_AGE, times[-1])]
    if sub.empty:
        raise ValueError("No messages at this time.")
    tracks = []
    for _, car in sub.groupby("sender_id"):
        t = car.timestamp.to_numpy()
        ix = t.searchsorted(times, side="right") - 1
        age = times - t[ix]
        good = (ix >= 0) & (age <= MAX_AGE) & car.in_area.to_numpy()[ix]
        if good.any():
            tracks.append((good.sum(), car.iloc[ix], good, age))
    frames = [[] for _ in times]
    for link, (_, rows, good, age) in enumerate(sorted(tracks, key=lambda x: -x[0])[:vehicles]):
        for i in np.flatnonzero(good):
            r = rows.iloc[i]
            frames[i].append(
                dict(
                    id=link,
                    lat=float(r.lat_deg),
                    lon=float(r.lon_deg),
                    heading=float(r.heading_deg),
                    speed=float(r.speed_mps),
                    age_ms=int(age[i]),
                )
            )
    if not any(frames):
        raise ValueError("No in-area BSMs at this time. Select a recorded time.")
    return frames

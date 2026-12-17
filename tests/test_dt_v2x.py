"""Run offline with python -m pytest tests/test_dt_v2x.py."""

import io
import json
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest

from dt_v2x.__main__ import application
from dt_v2x.project import Project
from dt_v2x.records import (
    FIELDS,
    RAW,
    distance,
    envelope,
    load_records,
    replay,
    scale,
    validate_bounds,
)

CENTER = [38.924, -77.237]
RADIUS = 340


def test_normalized_and_raw_amcd(tmp_path):
    records = pd.DataFrame(
        [
            [8, 1100, 38.9, -77.3, 90, 10],
            [8, 1000, 38.9, -77.3, 90, 10],
            [8, 1100, 38.91, -77.3, 90, 10],
            [8, 1200, 99, -77.3, 90, 10],
        ],
        columns=FIELDS,
    )
    raw = tmp_path / "sample.csv"
    parquet = tmp_path / "sample.parquet"
    records.rename(columns=dict(zip(FIELDS, RAW))).to_csv(raw, index=False)
    records.to_parquet(parquet, index=False)
    d = load_records(raw)
    pd.testing.assert_frame_equal(d, load_records(parquet))
    assert list(d.timestamp) == [1000, 1100]
    assert d.lat_deg.iloc[-1] == 38.91


def test_replay_uses_only_fresh_past_samples():
    data = pd.DataFrame(
        [
            [1, 1000, 38.91, -77.3, 30, 10],
            [1, 1150, 38.92, -77.4, 32, 11],
            [1, 1201, 38.99, -77.5, 32, 11],
            [2, 1450, 38.95, -77.6, 20, 10],
        ],
        columns=FIELDS,
    )
    data["in_area"] = [True, True, False, True]
    frames = replay(data, 1000, 1, 2)
    assert frames[1][0]["age_ms"] == 100 and frames[1][0]["lat"] == 38.91
    assert frames[2][0]["lat"] == 38.92
    assert not frames[3] and not frames[4]
    assert frames[5][0]["age_ms"] == 50
    assert not frames[7]


@pytest.mark.parametrize("b", [[1, 2, 1, 2], [38, 40, 40, 41], [np.nan, 10, 11, 12], [2, 1, 1, 2]])
def test_invalid_bounds(b):
    with pytest.raises(ValueError):
        validate_bounds(b)


@pytest.fixture(scope="module")
def studio(tmp_path_factory):
    p = Project(tmp_path_factory.mktemp("project"), samples=12000)
    p.prepare(CENTER, RADIUS)
    return p, application(p).test_client()


def test_manual_exclusions_and_random_reproducibility(studio):
    project, client = studio
    k = project.current
    sy, sx = scale(38.924)
    for xy in [(0, 0), (7.4, 80), (80, 8.4), (550, 35), (36, 50)]:
        x, y = xy
        coords = [38.924 + y / sy, -77.237 + x / sx]
        result = client.post("/api/site", json=dict(key=k, count=1, manual=[coords], vehicles=4))
        assert result.status_code == 400
        assert (
            client.post(
                "/api/trace",
                json=dict(
                    key=k, count=1, manual=[coords], vehicles=4, start=1700000000000, seconds=1
                ),
            ).status_code
            == 400
        )
    xy = [38.924 + 14 / sy, -77.237 + 16 / sx]
    selected = project.stations(k, 1, [xy])["sites"][0]
    assert selected["mode"] == "manual"
    assert [selected["lat"], selected["lon"]] == xy
    assert project.stations(k, seed=99) == project.stations(k, seed=99)
    for seed in range(75):
        site = project.stations(k, seed=seed)["sites"][0]
        lat, lon = site["lat"], site["lon"]
        s, w, n, e = envelope(CENTER, RADIUS)
        assert distance(CENTER, lat, lon) <= RADIUS
        assert s <= lat <= n and w <= lon <= e
        # Independent check against the fixture's horizontal and vertical street grid.
        for i in [-360, -180, 0, 180, 360]:
            assert abs((lat - 38.924) * sy - i) > 8.3
            assert abs((lon + 77.237) * sx - i) > 7.3


def test_stale_key_and_empty_area(studio):
    p, c = studio
    assert c.post("/api/site", json={"key": "old"}).status_code == 400
    assert c.post("/api/prepare", json={"center": [0, 0], "radius": 50}).status_code == 400
    assert c.get("/api/file/old/bundle.zip").status_code == 404
    assert (
        c.post(
            "/api/prepare",
            json={"center": CENTER, "radius": RADIUS},
            headers={"Origin": "https://other.example"},
        ).status_code
        == 403
    )


def test_rt_and_portable_bundle(studio):
    project, client = studio
    k = project.current
    response = client.post(
        "/api/trace",
        json=dict(key=k, start=1700000000000, seconds=1, seed=134, count=2, vehicles=4),
    )
    assert response.status_code == 200, response.data
    result = response.get_json()
    assert len(result["frames"]) == 11 and result["sites"][0]["mode"] == "auto"
    assert result["summary"]["min_active"] == 4
    assert result["summary"]["links"] == 88
    assert result["summary"]["tx"] == 44
    count = 0
    for frame in result["frames"]:
        cars = {x["id"]: x["xyz"] for x in frame["cars"]}
        for ray in frame["rays"]:
            vertices = [result["sites"][ray["bs"]]["xyz"], *ray["bounce"], cars[ray["id"]]]
            meters = np.linalg.norm(np.diff(vertices, axis=0), axis=1).sum()
            assert abs(meters - ray["delay_ns"] * 0.299792458) < 0.2
            count += 1
    assert count > 0
    with ZipFile(io.BytesIO(client.get(f"/api/file/{k}/bundle.zip").data)) as z:
        assert z.testzip() is None
        assert len(z.read("packets.csv").splitlines()) == 89
        assert any(n.endswith(".ply") for n in z.namelist())
        assert "scene.xml" in z.namelist()
        assert len(z.read("paths.csv").splitlines()) == count + 1
        data = json.loads(z.read("replay.json"))
        assert data["scenebaker"]["paper"].endswith("2608.04546")
        assert data["frames"] == result["frames"]


def test_partial_and_invalid_sites(studio):
    p, c = studio
    sy, sx = scale(38.924)
    xy = [38.924 + 14 / sy, -77.237 + 16 / sx]
    cfg = dict(key=p.current, count=3, manual=[None, xy], seed=8)
    mixed = c.post("/api/site", json=cfg).get_json()
    assert [s["mode"] for s in mixed["sites"]] == ["auto", "manual", "auto"]
    assert mixed == p.stations(**cfg)
    assert c.post("/api/site", json={**cfg, "manual": [xy, xy]}).status_code == 400
    outside = [38.924 + 280 / sy, -77.237 + 280 / sx]
    assert c.post("/api/site", json={**cfg, "manual": [outside]}).status_code == 400
    for count in [0, 33, 1.3]:
        assert c.post("/api/site", json={**cfg, "count": count}).status_code == 400


@pytest.mark.parametrize("radius", [25, 300, 1000])
def test_radius_extent(radius):
    s, w, n, e = envelope(CENTER, radius)
    assert abs(distance(CENTER, n, CENTER[1]) - radius) < 1e-5
    assert distance(CENTER, n, e) > radius


def test_clips_and_counts(studio):
    p, c = studio
    assert c.post("/api/prepare", json=dict(center=CENTER, radius=0)).status_code == 400
    assert (
        c.post(
            "/api/trace",
            json=dict(key=p.current, count=1, start=1700000000000, seconds=1, vehicles=9),
        ).status_code
        == 400
    )
    assert not p.mask[distance(CENTER, p.data.lat_deg, p.data.lon_deg) > RADIUS].any()


def test_los_only(tmp_path):
    from dt_v2x.radio import Radio

    p = Project(tmp_path, samples=2000, radio=Radio(max_depth=0))
    area = p.prepare(CENTER, RADIUS)
    run = p.run(area["key"], 1700000000000, seconds=1, count=2, seed=134, vehicles=4)
    rays = [r for frame in run["frames"] for r in frame["rays"]]
    assert rays and all(not r["bounce"] for r in rays)


def test_policy_in_browser(studio):
    import csv

    from dt_v2x.__main__ import load_policy

    p, _ = studio
    client = application(p, load_policy("examples.customize")).test_client()
    result = client.post(
        "/api/trace",
        json=dict(key=p.current, start=1700000000000, seconds=1, count=2, vehicles=4, seed=134),
    )
    assert result.status_code == 200
    assert result.get_json()["custom_hooks"] == ["packet_fn", "resource_fn"]
    with ZipFile(io.BytesIO(client.get(f"/api/file/{p.current}/bundle.zip").data)) as z:
        rows = list(csv.DictReader(io.StringIO(z.read("packets.csv").decode())))
    assert len(rows) == 88
    assert rows[0]["payload_bytes"] == "24"
    assert rows[0]["bits_per_symbol"] == "4"
    first = json.loads(rows[0]["tone_indices"])
    second = [json.loads(r["tone_indices"]) for r in rows if r["vehicle"] == "1"]
    assert len(set(first) & set(second[0])) == 12
    assert any(not set(first) & set(other) for other in second)

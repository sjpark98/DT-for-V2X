import csv
import subprocess
import sys

import numpy as np
import pytest

from dt_v2x.channel import (
    Channel,
    get_channel,
    latest_run,
    load_snapshot,
    read_replay,
    trace_snapshot,
)
from dt_v2x.geometry import osm_bounds
from dt_v2x.project import Project
from dt_v2x.starter import local_map, recording


def test_cfr_delay_and_power():
    ch = Channel(np.array([1 + 0j, 1 + 0j]), np.array([0, 1e-6]), np.array([0, 250]), 3.5e9)
    np.testing.assert_allclose(ch.cfr([0, 500000]), [2, 0], atol=1e-12)
    np.testing.assert_allclose(ch.cfr(0, dt_s=0.002), 0, atol=1e-12)
    assert ch.gain_db() == pytest.approx(10 * np.log10(4))
    assert ch.rms_delay_ns == pytest.approx(500)
    assert ch.rx_dbm(12, [0, 500000]) == pytest.approx(12 + 10 * np.log10(2))


def test_absence_and_no_path():
    replay = dict(
        radio=dict(frequency_hz=1e9),
        sites=[dict(id=1)],
        frames=[dict(ms=100, cars=[dict(id=0)], rays=[])],
    )
    ch = get_channel(replay, 0, 1, 100)
    assert not len(ch.a) and ch.rms_delay_ns is None and ch.gain_db() == -np.inf
    assert ch.cfr(0) == 0
    for idx in [(0, 1, 0), (1, 1, 100), (0, 2, 100)]:
        with pytest.raises(ValueError):
            get_channel(replay, *idx)


def test_independent_runs_and_restored_radios(tmp_path):
    p = Project(tmp_path, samples=5000)
    area = p.prepare([38.924, -77.237], 340)
    cfg = dict(key=area["key"], start=1700000000000, seconds=1, vehicles=4, count=2)
    old = p.run(**cfg, seed=134)
    first = latest_run(tmp_path)
    assert first == p.last_run and old["server_path"] == str(first)
    assert len(list(csv.DictReader((first / "links.csv").open()))) == 88
    assert (first / "channel.py").is_file()
    raw = read_replay(first)
    assert "server_path" not in raw
    assert read_replay(first / "bundle.zip") == raw
    p.run(**cfg, seed=21)
    assert latest_run(tmp_path) != first
    assert read_replay(first) == raw
    f = next(f for f in raw["frames"] if f["rays"])
    r = f["rays"][0]
    kw = dict(vehicle=r["id"], bs=r["bs"], frame_ms=f["ms"])
    ch = get_channel(first, **kw)
    assert ch.a.size > 0
    for src in [first, first / "bundle.zip"]:
        scene = load_snapshot(src, frame_ms=f["ms"])
        assert len(scene.transmitters) == 4 and len(scene.receivers) == 2
        for site in raw["sites"]:
            bs = scene.receivers[f"bs_{site['id']}"]
            np.testing.assert_allclose(np.array(bs.position).reshape(3), site["xyz"], atol=1e-4)
        for car in f["cars"]:
            tx = scene.transmitters[f"vehicle_{car['id']}"]
            np.testing.assert_allclose(np.array(tx.position).reshape(3), car["xyz"], atol=1e-4)
    scene, paths = trace_snapshot(first, **kw)
    assert len(scene.transmitters) == len(scene.receivers) == 1
    a, tau = paths.cir(normalize_delays=False, out_type="numpy")
    assert a.size and tau.size
    cmd = [
        sys.executable,
        str(first / "channel.py"),
        "--bs",
        str(r["bs"]),
        "--vehicle",
        str(r["id"]),
        "--frame-ms",
        str(f["ms"]),
    ]
    assert b"Carrier gain" in subprocess.check_output(cmd, cwd=tmp_path)


def test_real_starter_cache(tmp_path, monkeypatch):
    from dt_v2x import starter

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, n):
            yield b"sender_id,timestamp,lat_deg,lon_deg,heading_deg,speed_mps\n"
            yield b"0,123,38,-77,5,4\n"

    calls = []

    def download(*args, **kw):
        calls.append(kw)
        return Response()

    monkeypatch.setattr(starter.requests, "get", download)
    a = recording(tmp_path)
    assert a == recording(tmp_path) and len(calls) == 1
    assert "time_received" in calls[0]["params"]["$where"]
    assert osm_bounds(local_map(tmp_path)) == (38.909, -77.249, 38.936, -77.218)

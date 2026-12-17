from dataclasses import asdict, replace

import numpy as np
import pytest

from dt_v2x.packets import build_packet, receive, response, simulate
from dt_v2x.radio import Radio, Traffic


@pytest.mark.parametrize("bps", [2, 4, 6, 8])
def test_roundtrip(bps):
    payload = bytes(range(251))
    packet = build_packet(7, payload, Traffic(bits_per_symbol=bps))
    assert len(packet.symbols) == (len(payload) * 8 + bps - 1) // bps
    assert receive(packet, packet.symbols * 1j, packet.symbols * 0 + 1j) == (payload, 0)


def channel(i, delay=100, doppler=0):
    return dict(id=i, bs=0, real=0.3, imag=-0.5, delay_ns=delay, doppler_hz=doppler)


def replay():
    f = dict(cars=[dict(id=0), dict(id=1)], rays=[channel(0), channel(1)])
    return dict(
        start_ms=1000,
        step_ms=100,
        sites=[dict(id=0), dict(id=1)],
        frames=[dict(ms=i * 100, **f) for i in range(3)],
        radio=asdict(Radio()),
    )


def test_doppler_and_phase():
    radio = Radio(tones=4)
    h = response([channel(0, doppler=125)], radio, range(2, 6), 2).numpy()
    frequencies = (np.arange(4) - 2 + 4) * radio.spacing_hz
    t = np.array([0, 1 / radio.spacing_hz + radio.cp_s])
    expected = (0.3 - 0.5j) * np.exp(2j * np.pi * (125 * t[:, None] - frequencies * 1e-7))
    np.testing.assert_allclose(h, expected, atol=1e-6)


def test_reuse_and_traffic():
    recording = replay()
    radio = Radio.from_dict(
        dict(
            traffic=dict(payload_bytes=35),
            vehicles={"0": dict(every_n_frames=2), "1": dict(bits_per_symbol=4, power_dbm=0)},
        )
    )
    separate = list(simulate(recording, radio))
    assert separate == list(simulate(recording, radio))
    assert len(separate) == 10
    assert all(r["status"] == ("ok" if r["bs"] == 0 else "no_signal") for r in separate)
    assert all(r["interference_dbm"] is None for r in separate)
    radio.vehicles[1] = replace(radio.vehicles[1], resource=0)
    shared = list(simulate(recording, radio))
    assert len([r for r in shared if r["interference_dbm"] is not None]) == 4
    assert any(r["status"] == "corrupt" for r in shared)
    assert all(r["payload_bytes"] == 35 for r in shared)
    assert all(r["bit_errors"] is None for r in shared if r["status"] == "no_signal")


def test_custom_payload_and_rx_hook():
    deliveries = []

    def payload(car, t):
        return str(t).encode() if car["id"] == 0 else None

    def sink(row, packet, rx):
        if rx:
            deliveries.append(rx)

    rows = list(simulate(replay(), payload_fn=payload, on_receive=sink))
    assert len(rows) == 6 and deliveries == [b"1000", b"1100", b"1200"]


def test_invalid_profiles():
    with pytest.raises(ValueError):
        Traffic(bits_per_symbol=3)
    with pytest.raises(ValueError):
        list(simulate(replay(), Radio(frequency_hz=2.4e9)))
    with pytest.raises(ValueError):
        list(simulate(replay(), Radio(tones=1, traffic=Traffic(payload_bytes=1024))))


def test_partial_overlap_and_dynamic_scheduling():
    from dt_v2x.resources import frequency_band

    def packet_fn(car, time_ms, profile):
        return build_packet(car["id"], b"12345678", replace(profile, bits_per_symbol=2))

    def allocation(car, time_ms, radio):
        if car["id"] == 0:
            return frequency_band(radio, radio.frequency_hz, 8 * radio.spacing_hz)
        start = {1000: -4, 1100: 0, 1200: 4}[time_ms]
        return range(start, start + 8)

    rows = list(simulate(replay(), packet_fn=packet_fn, resource_fn=allocation))
    vehicle = [r for r in rows if r["bs"] == 0 and r["vehicle"] == 0]
    assert vehicle[0]["tone_count"] == 8
    assert vehicle[0]["interference_dbm"] - vehicle[1]["interference_dbm"] == pytest.approx(
        10 * np.log10(2), abs=1e-5
    )
    assert vehicle[2]["interference_dbm"] is None
    assert vehicle[2]["status"] == "ok"


def test_sparse_tones_and_skipped_vehicle():
    from dt_v2x.resources import frequency_band

    rows = list(
        simulate(
            replay(),
            payload_fn=lambda car, t: b"hello",
            resource_fn=lambda car, t, r: [-20, 0, 4] if car["id"] == 0 else None,
        )
    )
    assert len(rows) == 6
    assert rows[0]["tone_indices"] == "[-20,0,4]"
    assert rows[0]["status"] == "ok"
    with pytest.raises(ValueError):
        frequency_band(Radio(), 3.5e9, 1000)
    with pytest.raises(ValueError):
        list(
            simulate(
                replay(), payload_fn=lambda car, t: b"abc", resource_fn=lambda car, t, r: [1, 1]
            )
        )

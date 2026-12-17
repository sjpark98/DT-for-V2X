"""Uncoded uplink packets on traced SISO channels. CPU-only Sionna PHY."""

import json
import math
import struct
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import torch
from sionna.phy.channel import cir_to_ofdm_channel
from sionna.phy.mapping import Demapper, Mapper

from .radio import Radio, Traffic
from .resources import checked_tones, resource_block


@dataclass
class Packet:
    vehicle: int
    payload: bytes
    bits: np.ndarray
    symbols: torch.Tensor
    profile: Traffic

    @property
    def resource(self):
        return self.vehicle if self.profile.resource is None else self.profile.resource


@lru_cache(maxsize=4)
def _modem(bps):
    return (
        Mapper("qam", bps, device="cpu"),
        Demapper("maxlog", "qam", bps, hard_out=True, device="cpu"),
    )


def build_packet(vehicle: int, payload: bytes, profile: Traffic = Traffic()) -> Packet:
    """Map user bytes to unit-average-energy Sionna QAM symbols, MSB first."""
    if not isinstance(payload, bytes) or not 1 <= len(payload) <= 65535:
        raise ValueError("Supply 1 to 65535 bytes of application data.")
    bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
    bps = profile.bits_per_symbol
    padded = np.pad(bits, (0, (-len(bits)) % bps))
    x = _modem(bps)[0](torch.from_numpy(padded).float()[None])[0]
    return Packet(vehicle, payload, bits, x, profile)


def motion_payload(car, time_ms):
    """Compact example telemetry, using the time of the original fix."""
    return struct.pack(
        ">IQiiff",
        car["id"],
        time_ms - car["age_ms"],
        round(car["lat"] * 1e7),
        round(car["lon"] * 1e7),
        car["speed"],
        car["heading"],
    )


def grid(packet, width):
    """One row per OFDM symbol. Spread nominal total power across the tones."""
    length = math.ceil(len(packet.symbols) / width)
    data = torch.zeros((length, width), dtype=torch.complex64, device="cpu")
    data.flatten()[: len(packet.symbols)] = packet.symbols
    return data * math.sqrt(10 ** ((packet.profile.power_dbm - 30) / 10) / width)


def response(rays, radio, tones, rows):
    """Frequency response per symbol and tone with within-packet Doppler."""
    width = len(tones)
    if not rays:
        return torch.zeros((rows, width), dtype=torch.complex64, device="cpu")
    gains = torch.tensor(
        [complex(r["real"], r["imag"]) for r in rays], dtype=torch.complex128, device="cpu"
    )
    tau = torch.tensor([r["delay_ns"] * 1e-9 for r in rays], dtype=torch.float64, device="cpu")
    doppler = torch.tensor([r["doppler_hz"] for r in rays], dtype=torch.float64, device="cpu")
    time = torch.arange(rows, dtype=torch.float64, device="cpu") * (
        1 / radio.spacing_hz + radio.cp_s
    )
    taps = gains[:, None] * torch.exp(2j * torch.pi * doppler[:, None] * time)
    freqs = torch.tensor(tones, dtype=torch.float64, device="cpu") * radio.spacing_hz
    h = cir_to_ofdm_channel(
        freqs,
        taps.reshape(1, 1, 1, 1, 1, len(rays), rows),
        tau.reshape(1, 1, 1, -1),
        normalize=False,
    )
    return h.reshape(rows, width).to(torch.complex64)


def receive(packet, y, h):
    """Ideal per-tone equalization and hard decisions. Return bytes and bit errors."""
    n = len(packet.symbols)
    coeff = h.flatten()[:n]
    symbols = y.flatten()[:n]
    est = torch.where(coeff.abs() > 0, symbols / coeff, 0)
    decisions = _modem(packet.profile.bits_per_symbol)[1](est[None], torch.ones(1, device="cpu"))
    bits = decisions[0, : len(packet.bits)].numpy().astype(np.uint8)
    return np.packbits(bits).tobytes(), int((bits != packet.bits).sum())


def _dbm(watts):
    return 10 * math.log10(watts) + 30 if watts > 0 else None


def _power(x, n):
    return float(np.mean(np.abs(x.ravel()[:n]) ** 2))


@dataclass
class Transmission:
    packet: Packet
    tones: tuple[int, ...]
    tx: torch.Tensor
    custom: bool


def _schedule(frame, idx, time_ms, step_ms, radio, payload_fn, packet_fn, resource_fn):
    for car in frame["cars"]:
        v = car["id"]
        profile = radio.profile(v)
        if packet_fn is not None:
            pkt = packet_fn(car, time_ms, profile)
            if pkt is None:
                continue
            if not isinstance(pkt, Packet) or pkt.vehicle != v:
                raise ValueError("packet_fn must return a packet for the current vehicle or None.")
            if idx % pkt.profile.every_n_frames:
                continue
        else:
            if idx % profile.every_n_frames:
                continue
            if payload_fn is not None:
                payload = payload_fn(car, time_ms)
            elif profile.payload_bytes is not None:
                payload = np.random.default_rng([radio.seed, idx, v]).bytes(profile.payload_bytes)
            else:
                payload = motion_payload(car, time_ms)
            if payload is None:
                continue
            pkt = build_packet(v, payload, profile)
        indices = (
            resource_fn(car, time_ms, radio) if resource_fn else resource_block(radio, pkt.resource)
        )
        if indices is None:
            continue
        tones = checked_tones(radio, indices)
        rows = math.ceil(len(pkt.symbols) / len(tones))
        if rows * (1 / radio.spacing_hz + radio.cp_s) > step_ms / 1000:
            raise ValueError("Packet exceeds one replay frame. Add tones or reduce the payload.")
        yield Transmission(pkt, tones, grid(pkt, len(tones)), resource_fn is not None)


def _uplinks(bs, links, traffic, radio, noise_w, rng):
    """Sum actual complex symbols on shared (time, tone) cells at this receiver."""
    # Pack only occupied grid columns. Large gaps between bands cost no memory.
    columns = {tone: i for i, tone in enumerate(sorted({k for t in traffic for k in t.tones}))}
    signals = []
    total = np.zeros((max(len(t.tx) for t in traffic), len(columns)), dtype=np.complex128)
    for t in traffic:
        rays = links[bs, t.packet.vehicle]
        h = response(rays, radio, t.tones, len(t.tx))
        signal = (h * t.tx).numpy()
        bins = np.array([columns[k] for k in t.tones])
        total[: len(signal), bins] += signal
        signals.append((t, rays, h, signal, bins))
    noise = (rng.standard_normal(total.shape) + 1j * rng.standard_normal(total.shape)) * math.sqrt(
        noise_w / 2
    )
    for t, rays, h, signal, bins in signals:
        pkt = t.packet
        n = len(pkt.symbols)
        width = len(t.tones)
        y = total[: len(h), bins]
        p = _power(signal, n)
        other = _power(y - signal, n)
        rx = errors = None
        if p > 0:
            gain = math.sqrt(10 ** ((pkt.profile.power_dbm - 30) / 10) / width)
            samples = torch.from_numpy((y + noise[: len(h), bins]).astype(np.complex64))
            rx, errors = receive(pkt, samples, h * gain)
        delays = [r["delay_ns"] for r in rays]
        row = dict(
            vehicle=pkt.vehicle,
            bs=bs,
            resource=None if t.custom else pkt.resource,
            tone_indices=json.dumps(t.tones, separators=(",", ":")),
            tone_count=width,
            min_hz=radio.frequency_hz + min(t.tones) * radio.spacing_hz,
            max_hz=radio.frequency_hz + max(t.tones) * radio.spacing_hz,
            payload_bytes=len(pkt.payload),
            bits_per_symbol=pkt.profile.bits_per_symbol,
            power_dbm=pkt.profile.power_dbm,
            ofdm_symbols=len(h),
            paths=len(rays),
            rx_dbm=_dbm(p * width),
            interference_dbm=_dbm(other * width),
            sinr_db=10 * math.log10(p / (noise_w + other)) if p > 0 else None,
            cp_exceeded=(max(delays) - min(delays) > 1e9 * radio.cp_s) if delays else None,
            bit_errors=errors,
            status="no_signal" if rx is None else "ok" if errors == 0 else "corrupt",
        )
        yield row, pkt, rx


def simulate(
    replay, radio=None, *, packet_fn=None, resource_fn=None, payload_fn=None, on_receive=None
):
    """Yield one record per transmitted packet per station, including outages.

    packet_fn(car, unix_ms, profile) returns a Packet or None.
    resource_fn(car, unix_ms, radio) returns tone indices or None.
    payload_fn(car, unix_ms) is a bytes-only alternative to packet_fn.
    on_receive(row, packet, received_bytes) can consume application data in memory.
    """
    if packet_fn is not None and payload_fn is not None:
        raise ValueError("Choose either packet_fn or payload_fn.")
    original = Radio.from_dict(replay["radio"])
    radio = radio or original
    for key in ("frequency_hz", "site_height_m", "vehicle_height_m", "max_depth"):
        if getattr(radio, key) != getattr(original, key):
            raise ValueError(f"Changing {key} requires tracing the scene again.")
    # 290 K thermal noise per complex tone, including receiver noise figure.
    noise_w = 1.380649e-23 * 290 * radio.spacing_hz * 10 ** (radio.noise_figure_db / 10)
    for idx, frame in enumerate(replay["frames"]):
        time_ms = replay["start_ms"] + frame["ms"]
        links = defaultdict(list)
        for ray in frame["rays"]:
            links[ray["bs"], ray["id"]].append(ray)
        traffic = list(
            _schedule(
                frame, idx, time_ms, replay["step_ms"], radio, payload_fn, packet_fn, resource_fn
            )
        )
        if not traffic:
            continue
        for site in replay["sites"]:
            bs = site["id"]
            rng = np.random.default_rng([radio.seed, idx, bs])
            for stats, pkt, rx in _uplinks(bs, links, traffic, radio, noise_w, rng):
                row = dict(frame_ms=frame["ms"], timestamp_ms=time_ms, **stats)
                if on_receive is not None:
                    on_receive(row, pkt, rx)
                yield row

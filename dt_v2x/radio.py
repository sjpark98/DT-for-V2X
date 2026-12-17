"""Radio and traffic settings, independent of the map controls."""

import json
import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Traffic:
    """Settings for one vehicle. Vehicles on the same resource can collide."""

    bits_per_symbol: int = 2
    power_dbm: float = 20
    every_n_frames: int = 1
    resource: int | None = None
    payload_bytes: int | None = None

    def __post_init__(self):
        if type(self.bits_per_symbol) is not int or self.bits_per_symbol not in (2, 4, 6, 8):
            raise ValueError("Choose 2, 4, 6 or 8 bits per QAM symbol.")
        if not -100 <= self.power_dbm <= 100:
            raise ValueError("Invalid transmit power in dBm.")
        if self.resource is not None and (type(self.resource) is not int or self.resource < 0):
            raise ValueError("Resource indices must be nonnegative integers.")
        if type(self.every_n_frames) is not int or self.every_n_frames < 1:
            raise ValueError("Expected a positive integer frame period.")
        if self.payload_bytes is not None and (
            type(self.payload_bytes) is not int or not 1 <= self.payload_bytes <= 65535
        ):
            raise ValueError("Choose 1 to 65535 bytes per packet.")


@dataclass(frozen=True)
class Radio:
    frequency_hz: float = 3.5e9
    site_height_m: float = 10
    vehicle_height_m: float = 1.5
    max_depth: int = 2
    tones: int = 64
    spacing_hz: float = 15000
    cp_s: float = 0.000005
    noise_figure_db: float = 6
    seed: int = 42
    traffic: Traffic = field(default_factory=Traffic)
    vehicles: dict[int, Traffic] = field(default_factory=dict)

    def __post_init__(self):
        if not all(
            math.isfinite(x) and x > 0
            for x in (self.frequency_hz, self.site_height_m, self.vehicle_height_m, self.spacing_hz)
        ):
            raise ValueError("Frequency, antenna heights and tone spacing must be positive.")
        if type(self.max_depth) is not int or not 0 <= self.max_depth <= 8:
            raise ValueError("Use 0 to 8 reflections.")
        if type(self.tones) is not int or not 1 <= self.tones <= 4096:
            raise ValueError("Choose 1 to 4096 tones.")
        if type(self.seed) is not int or not 0 <= self.seed < 2**31:
            raise ValueError("Choose a nonnegative 31-bit seed.")
        if not math.isfinite(self.cp_s) or self.cp_s < 0 or not 0 <= self.noise_figure_db <= 100:
            raise ValueError("Invalid cyclic prefix or noise figure.")
        if any(type(k) is not int or k < 0 for k in self.vehicles):
            raise ValueError("Use nonnegative numeric replay IDs.")

    @classmethod
    def from_dict(cls, cfg):
        params = dict(cfg)
        defaults = params.pop("traffic", {})
        vehicles = params.pop("vehicles", {})
        return cls(
            **params,
            traffic=Traffic(**defaults),
            vehicles={int(k): Traffic(**{**defaults, **v}) for k, v in vehicles.items()},
        )

    @classmethod
    def read(cls, path):
        return cls.from_dict(json.loads(path.read_text()))

    def profile(self, vehicle_id):
        return self.vehicles.get(vehicle_id, self.traffic)

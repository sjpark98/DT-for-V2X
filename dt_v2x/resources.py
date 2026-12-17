"""Allocation helpers. Tone k is centered at carrier + k * spacing."""

import math
import operator
from itertools import islice

from .radio import Radio


def resource_block(radio: Radio, index: int) -> range:
    """Return one block of the configured width on the common OFDM grid."""
    first = operator.index(index) * radio.tones - radio.tones // 2
    return range(first, first + radio.tones)


def frequency_band(radio: Radio, center_hz: float, bandwidth_hz: float) -> range:
    """Allocate a contiguous band in Hz, snapping its center to the closest grid position."""
    width = bandwidth_hz / radio.spacing_hz
    if (
        not math.isfinite(width)
        or not 1 <= round(width) <= 4096
        or not math.isclose(width, round(width))
    ):
        raise ValueError("Bandwidth must span a whole number of tones from 1 to 4096.")
    n = round(width)
    start = (center_hz - radio.frequency_hz) / radio.spacing_hz - (n - 1) / 2
    if not math.isfinite(start):
        raise ValueError("Invalid center frequency.")
    # Break half-tone ties toward the lower frequency, as in resource_block.
    first = math.ceil(start - 0.5)
    if radio.frequency_hz + first * radio.spacing_hz <= 0:
        raise ValueError("Allocated frequencies must be positive.")
    return range(first, first + n)


def checked_tones(radio, indices):
    try:
        tones = tuple(operator.index(i) for i in islice(indices, 4097))
    except TypeError as error:
        raise ValueError("Return integer tone indices, or use frequency_band for Hz.") from error
    if not 1 <= len(tones) <= 4096 or len(set(tones)) != len(tones):
        raise ValueError("Allocate 1 to 4096 distinct tones per transmission.")
    if radio.frequency_hz + min(tones) * radio.spacing_hz <= 0:
        raise ValueError("Allocated frequencies must be positive.")
    return tones

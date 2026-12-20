"""Ownership of the external frame in integer print layers, before coating."""

from collections.abc import Iterable
from dataclasses import dataclass
from numbers import Integral
from typing import Literal


@dataclass(frozen=True, slots=True)
class FrameBand:
    start: int
    stop: int
    owner: Literal["backing", "outline"]


def plan_frame_layers(
    total_layers: int, face_intervals: Iterable[tuple[int, int]], *, through: bool,
) -> tuple[FrameBand, ...]:
    """Partition [0, total_layers) using the union of actual optical runs."""
    if not isinstance(total_layers, Integral) or total_layers < 0:
        raise ValueError("Invalid frame layer count")
    bands: list[FrameBand] = []
    cursor = 0
    for start, stop in sorted(face_intervals):
        if not (isinstance(start, Integral) and isinstance(stop, Integral)
                and 0 <= start < stop <= total_layers):
            raise ValueError(f"Invalid face interval [{start}, {stop}) for {total_layers} layers")
        if stop <= cursor:
            continue
        if start > cursor:
            bands.append(FrameBand(cursor, start, "backing"))
        elif bands:
            start = bands.pop().start
        bands.append(FrameBand(start, stop, "outline"))
        cursor = stop
    if through and total_layers:
        return (FrameBand(0, total_layers, "outline"),)
    if cursor < total_layers:
        bands.append(FrameBand(cursor, total_layers, "backing"))
    return tuple(bands)

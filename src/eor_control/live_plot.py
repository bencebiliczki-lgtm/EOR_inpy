"""Bounded display buffers, independent of durable measurement storage."""

from collections.abc import Iterator

import numpy as np
from numpy.typing import NDArray


def volume_axis_range(values: NDArray[np.float64]) -> tuple[float, float]:
    """Cover measured net volumes, including stationary or decreasing volume."""
    finite = values[np.isfinite(values)]
    if not finite.size:
        return 0.0, 1.0
    lower, upper = float(finite.min()), float(finite.max())
    if lower == upper:
        margin = max(0.5, abs(lower) * 0.01)
        lower = max(0.0, lower - margin) if lower >= 0.0 else lower - margin
        upper += margin
    return lower, upper


class PlotSeries:
    """Mirrored circular array exposing chronological, zero-copy slices.

    Each value is stored twice so a wrapped window is still contiguous. Only
    the GUI thread owns these arrays; they must never be used for raw storage.
    """

    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._data = np.empty(capacity * 2, dtype=np.float64)
        self._start = 0
        self._size = 0

    def append(self, value: float) -> None:
        index = (self._start + self._size) % self._capacity
        self._data[index] = self._data[index + self._capacity] = value
        if self._size == self._capacity:
            self._start = (self._start + 1) % self._capacity
        else:
            self._size += 1

    def popleft(self) -> None:
        if not self._size:
            raise IndexError("empty plot series")
        self._start = (self._start + 1) % self._capacity
        self._size -= 1

    def clear(self) -> None:
        self._start = self._size = 0

    def view(self) -> NDArray[np.float64]:
        return self._data[self._start : self._start + self._size]

    def __len__(self) -> int:
        return self._size

    def __getitem__(self, index: int) -> float:
        return float(self.view()[index])

    def __iter__(self) -> Iterator[float]:
        return (float(value) for value in self.view())

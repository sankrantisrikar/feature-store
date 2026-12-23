"""Invented courier data: orders, how late they came, and when the store heard about it. Nothing here is real."""
from __future__ import annotations

from dataclasses import dataclass, fields

import numpy as np

from .definitions import DAY, HOUR, MINUTE, Feature, Source, View

START = 1_767_225_600  # 1 January 2026, 00:00 UTC
DELIVERIES = Source("deliveries", ("courier", "kitchen"), ("seconds_late", "was_late"))
COURIER = View("courier", 1, DELIVERIES, "courier", (
    Feature("deliveries_1h", "count", HOUR),
    Feature("late_share_24h", "mean", DAY, "was_late"),
    Feature("seconds_late_7d", "mean", 7 * DAY, "seconds_late"),
    Feature("last_seconds_late", "last", DAY, "seconds_late"),
), ttl=6 * HOUR)
KITCHEN = View("kitchen", 1, DELIVERIES, "kitchen", (
    Feature("deliveries_2h", "count", 2 * HOUR),
    Feature("late_share_24h", "mean", DAY, "was_late"),
    Feature("seconds_late_2h", "mean", 2 * HOUR, "seconds_late"),
    Feature("worst_2h", "max", 2 * HOUR, "seconds_late"),
), ttl=6 * HOUR)
VIEWS = [COURIER, KITCHEN]


@dataclass(frozen=True)
class World:
    """One entry per order, in the order they were placed."""
    placed_at: np.ndarray
    courier: np.ndarray
    kitchen: np.ndarray
    happened_at: np.ndarray  # delivered
    arrived_at: np.ndarray   # the store heard about it
    seconds_late: np.ndarray

    @property
    def was_late(self) -> np.ndarray:
        return (self.seconds_late > 0).astype(np.int64)

    def where(self, chosen: np.ndarray) -> World:
        return World(*(getattr(self, field.name)[chosen] for field in fields(self)))

    def events(self, chosen: np.ndarray) -> dict[str, np.ndarray]:
        """The chosen deliveries as the store receives them. `chosen` holds positions, in arrival order."""
        return {"event_id": np.array([f"order-{i}" for i in chosen], dtype=object),
                "happened_at": self.happened_at[chosen], "courier": self.courier[chosen],
                "kitchen": self.kitchen[chosen], "seconds_late": self.seconds_late[chosen],
                "was_late": self.was_late[chosen]}


def drifting(rng: np.random.Generator, steps: int, count: int, spread: float, memory: float) -> np.ndarray:
    """`count` slow random walks that are pulled back to zero, one column each."""
    walk = np.zeros((steps, count))
    walk[0] = rng.normal(0, spread, count)
    for step in range(1, steps):
        walk[step] = memory * walk[step - 1] + rng.normal(0, spread * np.sqrt(1 - memory**2), count)
    return walk


def make_world(seed: int, days: int, couriers: int = 40, kitchens: int = 15, per_day: int = 600,
               late_share: float = 0.15, mean_delay: int = 4 * HOUR) -> World:
    """Lateness has a courier part that drifts by day, a kitchen part that drifts by hour, and noise.

    Most deliveries reach the store within seconds. A share of them waits in a phone without signal, for hours.
    """
    rng = np.random.default_rng(seed)
    n = days * per_day
    clock = rng.integers(0, days, n) * DAY + np.minimum(rng.beta(2.5, 2, n) * 15 * HOUR + 8 * HOUR, DAY - 1)
    placed = np.sort(clock.astype(np.int64))
    courier, kitchen = rng.integers(0, couriers, n), rng.integers(0, kitchens, n)
    courier_part = drifting(rng, days, couriers, 4 * MINUTE, 0.9)[placed // DAY, courier]
    kitchen_part = drifting(rng, days * 24, kitchens, 5 * MINUTE, 0.9)[placed // HOUR, kitchen]
    late = (-5 * MINUTE + courier_part + kitchen_part + rng.normal(0, 8 * MINUTE, n)).round().astype(np.int64)
    happened = START + placed + np.maximum(35 * MINUTE + late, 5 * MINUTE)
    offline = rng.random(n) < late_share
    delay = np.where(offline, rng.exponential(mean_delay, n), rng.integers(1, 20, n)).astype(np.int64)
    return World(START + placed, np.array([f"courier-{c + 1:02d}" for c in courier], dtype=object),
                 np.array([f"kitchen-{k + 1:02d}" for k in kitchen], dtype=object), happened, happened + delay, late)

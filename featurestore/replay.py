"""Run a store through an invented world in the order of the clock, as a small production system would."""
from __future__ import annotations

import heapq

import numpy as np

from .store import FeatureStore
from .world import DELIVERIES, VIEWS, World


def replay(world: World, begin: int, end: int, run_every: int, job_seconds: int = 20) -> FeatureStore:
    """Events arrive, runs are computed and published on a schedule, and every order asks for its features.

    Everything that arrived before `begin` is loaded first.
    """
    store = FeatureStore()
    for view in VIEWS:
        store.register(view)
    order = np.argsort(world.arrived_at, kind="stable")
    arrivals = world.arrived_at[order]
    delivered = 0
    computed = []  # runs waiting for their job to finish

    def deliver(until: int) -> None:
        """Hand over everything that arrived before this moment."""
        nonlocal delivered
        stop = int(np.searchsorted(arrivals, until))
        store.ingest(DELIVERIES, world.events(order[delivered:stop]), arrivals[delivered:stop])
        delivered = stop

    def publish(now: int) -> None:
        """Publish the computed runs if their job finished before this moment."""
        if computed and computed[0].cutoff + job_seconds < now:
            finished = computed[0].cutoff + job_seconds
            deliver(finished)
            for run in computed:
                store.online.publish(run, finished)
            computed.clear()

    deliver(begin)
    orders = ((int(world.placed_at[i]), 0, int(i))
              for i in np.flatnonzero((world.placed_at >= begin) & (world.placed_at < end)))
    runs = ((cutoff, 1, -1) for cutoff in range(begin, end, run_every))
    for now, is_run, i in heapq.merge(orders, runs):
        publish(now)
        deliver(now)
        if is_run:
            computed.extend(store.prepare(view, now) for view in VIEWS)
        else:
            store.serve(f"order-{i}", VIEWS, {"courier": world.courier[i], "kitchen": world.kitchen[i]}, now)
    publish(end)
    deliver(end)
    store.online.advance(end)
    return store

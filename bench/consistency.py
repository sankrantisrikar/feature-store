"""Replay a week through the real store, log what was served, and compare it with each offline answer.

  python -m bench.consistency
"""
import heapq

import numpy as np

from bench.common import Recorder
from featurestore import FeatureStore
from featurestore.definitions import DAY, MINUTE
from featurestore.world import DELIVERIES, START, VIEWS, make_world

SEEDS = range(3)
WARM_UP, WEEK = 7, 7  # days
JOB_SECONDS = 20
SETTINGS = [(0.0, 15), (0.05, 15), (0.15, 5), (0.15, 15), (0.15, 60), (0.30, 15)]  # late share, minutes between runs
AGAINST = ["served", "known", "event_time"]


def replay(seed: int, late_share: float, every_minutes: int) -> FeatureStore:
    """One week in the order of the clock. Each request is one order asking for both views."""
    world = make_world(seed, WARM_UP + WEEK, late_share=late_share)
    store = FeatureStore()
    for view in VIEWS:
        store.register(view)
    begin, end = START + WARM_UP * DAY, START + (WARM_UP + WEEK) * DAY
    order = np.argsort(world.arrived_at, kind="stable")
    early = order[world.arrived_at[order] < begin]
    store.ingest(DELIVERIES, world.events(early), world.arrived_at[early])

    requests = ((int(world.placed_at[i]), 0, int(i)) for i in np.flatnonzero(world.placed_at >= begin))
    runs = ((cutoff, 1, None) for cutoff in range(begin, end, every_minutes * MINUTE))
    waiting = list(order[(world.arrived_at[order] >= begin) & (world.arrived_at[order] < end)])
    prepared = []

    def deliver(until: int) -> None:
        """Hand over everything that arrived before this moment."""
        count = int(np.searchsorted(world.arrived_at[waiting], until)) if waiting else 0
        if count:
            store.ingest(DELIVERIES, world.events(np.array(waiting[:count])), world.arrived_at[waiting[:count]])
            del waiting[:count]

    def publish_if_done(now: int) -> None:
        if prepared and prepared[0].cutoff + JOB_SECONDS < now:
            finished = prepared[0].cutoff + JOB_SECONDS
            deliver(finished)
            for run in prepared:
                store.online.publish(run, finished)
            prepared.clear()

    for now, kind, i in heapq.merge(requests, runs):
        publish_if_done(now)
        deliver(now)
        if kind == 0:
            store.serve(f"order-{i}", VIEWS, {"courier": world.courier[i], "kitchen": world.kitchen[i]}, now)
        else:
            prepared.extend(store.prepare(view, now) for view in VIEWS)
    deliver(end)
    store.online.advance(end)
    return store


def main() -> None:
    recorder = Recorder("consistency")
    rows = []
    for late_share, every in SETTINGS:
        per_seed = []
        for seed in SEEDS:
            store = replay(seed, late_share, every)
            checks = {a: [store.check_served(view, a) for view in VIEWS] for a in AGAINST}
            per_seed.append({"compared": sum(c.compared for c in checks["served"]),
                             "different": {a: sum(len(c.different) for c in checks[a]) for a in AGAINST},
                             "by_view": {a: {v.name: len(c.different) for v, c in zip(VIEWS, checks[a], strict=True)}
                                         for a in AGAINST}})
            store.close()
        total = sum(s["compared"] for s in per_seed)
        rows.append({"late_share": late_share, "run_every_minutes": every, "compared": total,
                     "different": {a: sum(s["different"][a] for s in per_seed) for a in AGAINST},
                     "rate": {a: round(sum(s["different"][a] for s in per_seed) / total, 4) for a in AGAINST},
                     "rate_per_seed": {a: [round(s["different"][a] / s["compared"], 4) for s in per_seed]
                                       for a in AGAINST}, "per_seed": per_seed})
        print(rows[-1]["late_share"], every, total, rows[-1]["rate"], flush=True)
    recorder.save({"data": "synthetic", "seeds": len(SEEDS), "days_replayed": WEEK, "job_seconds": JOB_SECONDS,
                   "mean_delay_hours": 4, "settings": rows})
    if any(row["different"]["served"] for row in rows):
        raise SystemExit("A served value differs from the offline 'served' answer. That is a fault.")


if __name__ == "__main__":
    main()

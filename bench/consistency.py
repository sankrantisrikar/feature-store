"""Replay a week through the real store, log what was served, and compare it with each offline answer.

  python -m bench.consistency
"""
from bench.common import Recorder
from featurestore.definitions import DAY, MINUTE
from featurestore.replay import replay
from featurestore.world import START, VIEWS, make_world

SEEDS = range(3)
WARM_UP, WEEK = 7, 7  # days
JOB_SECONDS = 20
SETTINGS = [(0.0, 15), (0.05, 15), (0.15, 5), (0.15, 15), (0.15, 60), (0.30, 15)]  # late share, minutes between runs
AGAINST = ["served", "known", "event_time"]


def main() -> None:
    recorder = Recorder("consistency")
    rows = []
    for late_share, every in SETTINGS:
        per_seed = []
        for seed in SEEDS:
            world = make_world(seed, WARM_UP + WEEK, late_share=late_share)
            store = replay(world, START + WARM_UP * DAY, START + (WARM_UP + WEEK) * DAY, every * MINUTE, JOB_SECONDS)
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

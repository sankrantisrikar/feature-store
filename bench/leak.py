"""What a leaky join costs: the score each join claims offline, and the score the same model gets live.

  python -m bench.leak
"""
import numpy as np

from bench.common import Recorder, add_schedule, interval, loaded_store, sign_flip_p
from featurestore.definitions import DAY
from featurestore.model import as_matrix, auc, fit, log_loss
from featurestore.world import START, VIEWS, make_world

WORLDS = 20
WARM_UP, OFFLINE, HOLDOUT, LIVE = 7, 28, 7, 14  # days; the holdout is the end of the offline part
RUN_EVERY = 15 * 60
JOINS = ["same_day", "event_time", "known", "served", "previous_day"]


def one_world(seed: int) -> dict:
    """Train on the first three offline weeks, claim on the fourth, then go live."""
    days = WARM_UP + OFFLINE + LIVE
    world = make_world(seed, days)
    store = loaded_store(world)
    add_schedule(store, START, START + (days + 1) * DAY, RUN_EVERY)
    store.online.advance(START + (days + 3) * DAY)
    offline_end = START + (WARM_UP + OFFLINE) * DAY
    holdout_start = offline_end - HOLDOUT * DAY
    train = (world.placed_at >= START + WARM_UP * DAY) & (world.placed_at < holdout_start)
    # Training needs the outcome, so an order delivered or reported after the training moment is left out.
    train &= world.arrived_at < holdout_start
    holdout = (world.placed_at >= holdout_start) & (world.placed_at < offline_end)
    live = world.placed_at >= offline_end
    late = world.was_late
    keys = {"courier": world.courier, "kitchen": world.kitchen}

    features = {join: as_matrix(store.training_set(VIEWS, keys, world.placed_at, join).rows) for join in JOINS}
    result = {"orders": {"train": int(train.sum()), "holdout": int(holdout.sum()), "live": int(live.sum())},
              "late": float(late[live].mean())}
    for join in JOINS:
        model = fit(features[join][train], late[train])
        claimed = model.predict(features[join][holdout])
        real = model.predict(features["served"][live])  # production has nothing else to offer
        same_orders = model.predict(features["served"][holdout])  # the claim's own orders, with what was really served
        result[join] = {"claimed": auc(late[holdout], claimed), "live": auc(late[live], real),
                        "claimed_loss": log_loss(late[holdout], claimed), "live_loss": log_loss(late[live], real),
                        "same_orders": auc(late[holdout], same_orders)}
    store.close()
    return result


def main() -> None:
    recorder = Recorder("leak")
    worlds = [one_world(seed) for seed in range(WORLDS)]
    summary = {}
    for join in JOINS:
        summary[join] = {key: interval([w[join][key] for w in worlds]) for key in worlds[0][join]}
        for name, against in (("inflation", [w[join]["claimed"] - w[join]["same_orders"] for w in worlds]),
                              ("live_minus_known", [w[join]["live"] - w["known"]["live"] for w in worlds])):
            summary[join][name] = {"difference": interval(against), "p": sign_flip_p(against)}
        print(join, summary[join])
    recorder.save({
        "data": "synthetic", "worlds": WORLDS, "days": {"warm_up": WARM_UP, "offline": OFFLINE, "holdout": HOLDOUT,
                                                        "live": LIVE}, "run_every_minutes": RUN_EVERY // 60,
        "late_events": {"share": 0.15, "mean_delay_hours": 4},
        "orders_per_world": worlds[0]["orders"], "late_orders_live": interval([w["late"] for w in worlds]),
        "joins": summary, "per_world": [{j: {k: round(v, 4) for k, v in w[j].items()} for j in JOINS} for w in worlds]})


if __name__ == "__main__":
    np.seterr(all="raise", under="ignore")
    main()

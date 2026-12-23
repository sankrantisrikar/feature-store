# Experiments and timings

Everything runs on invented data ([`featurestore/world.py`](../featurestore/world.py)): orders, couriers, kitchens, how late each
order came, and when the store heard about it. Tables are copied from `results/*.json` by `python -m bench.report`; CI fails if
they differ. Rerun with `make bench`.

<!-- table:runs -->
<!-- end -->

Machine: Apple M4, 10 cores, 16 GB, Python 3.13, DuckDB 2.0.1 limited to 3 threads. **It was not quiet:** other projects were
being built on it, as the load average shows.

## 1. What a wrong join costs

`python -m bench.leak`. In each of 20 worlds, 40 couriers and 15 kitchens handle 600 orders a day. About a third are late.

| Days | Use |
|---|---|
| 1 to 7 | Fill the windows |
| 8 to 28 | Train |
| 29 to 35 | Holdout: the score each join *claims*, with features built by the same join |
| 36 to 49 | Live: the same model on features as served, with runs every 15 minutes |

- Eight features from two views, one logistic regression with a fixed penalty. Nothing was tuned.
- Orders whose result had not arrived by the end of day 28 are left out of training, for every join.
- 15% of deliveries are reported late, by 4 hours on average. The rest arrive within 20 seconds.
- Intervals resample the 20 worlds (10,000 times). p-values are exact paired sign-flip tests over the worlds, not corrected
  for the number of comparisons.
- "Live" uses the offline *served* answer over a list of run times, not 5,000 real runs per world. Experiment 2 and the tests
  show the two are identical.

<!-- table:leak -->
<!-- end -->

"Claim too high by" compares the claim with the same model on the **same** holdout orders, using served values. That removes
the difference between one week and the next.

<!-- table:leak-details -->
<!-- end -->

How to read it:

- Not all of the same-day table's live loss comes from leakage. Its values also describe the wrong moment (midnight). The
  previous-day table has only that second problem, and does about equally badly live. What the leak adds is the false claim.
- The previous-day table claims *less* than it gets, because live it is fed fresher values than it was trained on.
- *Event time only* is a small, consistent overstatement. Its live score is not worse than *known*.

## 2. Do serving and training agree?

`python -m bench.consistency`. For each setting and 3 seeds, the second week of a world is replayed in clock order: events
arrive, runs are computed and published 20 seconds later, and every order reads both views. Each read is logged, then compared
with the offline answers. Values must be identical; there is no tolerance.

<!-- table:agree -->
<!-- end -->

- **Differ from *served*:** the consistency promise. The script exits with an error if this is not zero.
- **Differ from *known*:** staleness. It depends on the run interval, hardly on late events: a late event is unknown to both.
- **Differ from *event time only*:** staleness plus late events.
- These are shares of answers with at least one different value, not sizes. Experiment 1 shows that 15 minutes of staleness
  did not change the live AUC here.

## 3. Speed

`python -m bench.speed`: 1,008,000 events over 90 days, 5,000 couriers, 50 kitchens. Every pair is checked to give equal
answers. Medians with the range over 3 repeats (7 for runs).

<!-- table:work -->
<!-- end -->

- The training join gains from splitting time into blocks when entities have long histories (kitchens: about 20,000 events
  each). For couriers (about 200 each) it hardly matters.
- The backfill stores about a quarter of the rows. The time saved is smaller, because finding what changed also costs time.
- The slow version used by the tests, which looks at every event in Python, needs about 25 to 30 ms per row for a *single*
  feature. It was timed on 20 rows only.

### One read

Single thread, in one process, no network. A read of one entity, 5,000 times (200 for DuckDB).

<!-- table:reads -->
<!-- end -->

The indexed SQLite version is the fair rival. It is slower per read and grows with the number of events in the window, but it
is never stale. With windows this small, computing on request would be a reasonable design.

## 4. Planted bugs

`make mutants` copies the code, plants one bug, and runs the tests that need no browser. The clean copy runs first and must
pass.

<!-- table:mutations -->
<!-- end -->

An earlier version of the serving test missed "late events do not trigger an update"; only the backfill test caught it. The
delays used in the test were equal to the windows, so an event leaving one window happened to trigger the missing update.
The test now also uses delays that match no window, and reads after every run.

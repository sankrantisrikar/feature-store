# Experiments and timings

Everything runs on invented data ([`featurestore/world.py`](../featurestore/world.py)): orders, couriers, kitchens, how late each
order came, and when the store heard about it. Tables are copied from `results/*.json` by `python -m bench.report`; CI fails if
they differ. Rerun with `make bench`.

<!-- table:runs -->
| File | Date (UTC) | Commit | Time | Load average |
| --- | ---: | ---: | ---: | ---: |
| `results/leak.json` | 2026-12-23 22:29 | `04a1132` | 18 s | 4.4 → 3.9 |
| `results/consistency.json` | 2026-12-23 22:31 | `04a1132` | 124 s | 3.9 → 3.6 |
| `results/speed.json` | 2026-12-23 22:32 | `04a1132` | 26 s | 3.6 → 3.6 |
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
| Training join | AUC claimed offline | AUC on later live orders | Claim too high by |
| --- | ---: | ---: | ---: |
| Same-day table | 0.808 (0.803 to 0.813) | 0.664 (0.658 to 0.670) | +0.141 (+0.136 to +0.146) |
| Event time only | 0.715 (0.708 to 0.723) | 0.710 (0.705 to 0.716) | +0.005 (+0.004 to +0.006) |
| **Known at that moment** | 0.712 (0.705 to 0.720) | 0.710 (0.705 to 0.716) | +0.002 (+0.001 to +0.002) |
| **As served** | 0.710 (0.703 to 0.718) | 0.710 (0.705 to 0.716) | 0.000 (0.000 to 0.000) |
| Previous-day table | 0.636 (0.629 to 0.644) | 0.655 (0.646 to 0.664) | −0.019 (−0.026 to −0.012) |
<!-- end -->

"Claim too high by" compares the claim with the same model on the **same** holdout orders, using served values. That removes
the difference between one week and the next.

<!-- table:leak-details -->
| Training join | Same orders, served values | p (claim too high) | Live AUC minus *known* | p | Log loss claimed | Log loss live |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Same-day table | 0.666 | <0.001 | −0.046 (−0.049 to −0.043) | <0.001 | 0.487 | 0.637 |
| Event time only | 0.710 | <0.001 | 0.000 (0.000 to 0.000) | 0.044 | 0.560 | 0.572 |
| **Known at that moment** | 0.710 | <0.001 | 0.000 (0.000 to 0.000) | 1.000 | 0.562 | 0.572 |
| **As served** | 0.710 | 1.000 | 0.000 (0.000 to 0.000) | 0.631 | 0.563 | 0.572 |
| Previous-day table | 0.656 | <0.001 | −0.055 (−0.063 to −0.048) | <0.001 | 0.600 | 0.607 |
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
| Events reported late | Run every | Served values checked | Differ from *served* | Differ from *known* | Differ from *event time only* |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0% | 15 min | 25,102 | 0.0% | 52.1% | 52.3% |
| 5% | 15 min | 25,102 | 0.0% | 51.7% | 61.7% |
| 15% | 5 min | 25,102 | 0.0% | 26.5% | 63.3% |
| 15% | 15 min | 25,102 | 0.0% | 50.9% | 73.3% |
| 15% | 60 min | 25,102 | 0.0% | 81.1% | 88.2% |
| 30% | 15 min | 25,102 | 0.0% | 49.5% | 82.2% |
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
| Work | This store | Simpler way | What that is | Faster by |
| --- | ---: | ---: | ---: | ---: |
| 100,000 training rows, courier view | 0.14 (0.14 to 0.14) s | 0.16 (0.16 to 0.16) s | plain SQL join | 1.2× |
| 100,000 training rows, kitchen view | 0.40 (0.39 to 0.41) s | 1.47 (1.47 to 1.48) s | plain SQL join | 3.7× |
| Backfill, 7 days of hourly runs | 0.36 (0.35 to 0.36) s | 0.40 (0.39 to 0.40) s | every courier at every run | 1.1× |
| Backfill, 30 days of hourly runs | 1.11 (1.10 to 1.12) s | 1.51 (1.50 to 1.54) s | every courier at every run | 1.4× |
| One run, 15 minutes of new events | 17 (15 to 19) ms | 30 (28 to 30) ms | every courier | 1.8× |
<!-- end -->

- The training join gains from splitting time into blocks when entities have long histories (kitchens: about 20,000 events
  each). For couriers (about 200 each) it hardly matters.
- The backfill stores about a quarter of the rows. The time saved is smaller, because finding what changed also costs time.
- The slow version used by the tests, which looks at every event in Python, needs about 25 to 30 ms per row for a *single*
  feature. It was timed on 20 rows only.

### One read

Single thread, in one process, no network. A read of one entity, 5,000 times (200 for DuckDB).

<!-- table:reads -->
| View | Way | p50 (µs) | p95 (µs) | p99 (µs) | Reads |
| --- | ---: | ---: | ---: | ---: | ---: |
| courier, 15 events in the window | Online store | 7 | 10 | 16 | 5,000 |
| courier, 15 events in the window | Online store, and log what was served | 16 | 19 | 24 | 5,000 |
| courier, 15 events in the window | Compute on request, indexed SQLite | 23 | 31 | 36 | 5,000 |
| courier, 15 events in the window | Compute on request, DuckDB event log | 2,223 | 2,746 | 2,924 | 200 |
| kitchen, 225 events in the window | Online store | 7 | 11 | 16 | 5,000 |
| kitchen, 225 events in the window | Online store, and log what was served | 16 | 19 | 24 | 5,000 |
| kitchen, 225 events in the window | Compute on request, indexed SQLite | 134 | 148 | 155 | 5,000 |
| kitchen, 225 events in the window | Compute on request, DuckDB event log | 1,982 | 2,626 | 2,914 | 200 |
<!-- end -->

The indexed SQLite version is the fair rival. It is slower per read and grows with the number of events in the window, but it
is never stale. With windows this small, computing on request would be a reasonable design.

## 4. Planted bugs

`make mutants` copies the code, plants one bug, and runs the tests that need no browser. The clean copy runs first and must
pass.

<!-- table:mutations -->
| Planted bug | Caught | First test to fail |
| --- | ---: | ---: |
| arrival time is ignored | yes | `test_every_answer_matches_a_scan_of_all_events` |
| an event that arrives in the same second counts | yes | `test_every_answer_matches_a_scan_of_all_events` |
| an event that happens in the same second counts | yes | `test_every_answer_matches_a_scan_of_all_events` |
| the window is one second short | yes | `test_every_answer_matches_a_scan_of_all_events` |
| the longest window is one second short | yes | `test_every_answer_matches_a_scan_of_all_events` |
| only one block of time is searched | yes | `test_every_answer_matches_a_scan_of_all_events` |
| ties in 'last' are broken by the first arrival | yes | `test_every_answer_matches_a_scan_of_all_events` |
| 'last' means last to arrive | yes | `test_every_answer_matches_a_scan_of_all_events` |
| events leaving a window do not trigger an update | yes | `test_served_values_match_the_promise` |
| late events do not trigger an update | yes | `test_served_values_match_the_promise` |
| events in the second of the last cutoff are missed | yes | `test_served_values_match_the_promise` |
| events that never counted still cause rows | yes | `test_a_backfill_equals_live_runs_whenever_it_is_done` |
| a run is visible in the second it is published | yes | `test_reads_in_the_second_of_a_publish_agree` |
| the time to live is ignored | yes | `test_served_values_match_the_promise` |
| the time to live ends one second early | yes | `test_served_values_match_the_promise` |
| the previous row is not kept | yes | `test_reads_in_the_second_of_a_publish_agree` |
| a run is published row by row | yes | `test_a_crash_while_publishing_leaves_the_old_run` |
| a slow job may overwrite a newer run | yes | `test_two_jobs_at_once_cannot_overwrite_each_other` |
| the store's clock may go back | yes | `test_the_clock_cannot_go_back` |
| a definition may change without a new version | yes | `test_a_changed_definition_needs_a_new_version` |
| offline picks a run published in the same second | yes | `test_served_values_match_the_promise` |
| questions about the future are answered | yes | `test_the_future_cannot_be_asked_about` |
| the same-day table ends at the start of the day | yes | `test_every_answer_matches_a_scan_of_all_events` |
<!-- end -->

Two gaps were found this way and closed:

- The serving test missed "late events do not trigger an update"; only the backfill test caught it. The delays in the test were
  equal to the windows, so an event leaving one window happened to trigger the missing update. The test now also uses delays
  that match no window, and reads after every run.
- "A run is published row by row" was missed by all tests. Rows of an unfinished run are invisible until the run is recorded,
  so the crash looked harmless. The damage only shows after the next run, to a read in the second it is published. The crash
  test now checks that moment.

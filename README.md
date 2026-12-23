# Feature Store

A small feature store that trains a model only on what was known at the time, and proves that serving and training agree.

[![tests](https://github.com/sankrantisrikar/feature-store/actions/workflows/ci.yml/badge.svg)](https://github.com/sankrantisrikar/feature-store/actions/workflows/ci.yml)

![The guided demo: one training row on two time axes, two wrong joins, a delivery that arrives late, a refused change to the past, and what the wrong join costs](docs/media/demo.gif)

This is a real recording of the app running locally ([video](docs/media/demo.mp4)). You can also [click through a recorded run](https://sankrantisrikar.github.io/feature-store/demo/). That page replays saved answers; nothing is running behind it.

```bash
git clone https://github.com/sankrantisrikar/feature-store.git
cd feature-store
make demo
```

Needs Python 3.12 or newer (tested on 3.13). No API key and no account. All data is invented.

## The problem

A model predicts whether a food order will be late. One input is *the share of this courier's orders that were late in the last 24 hours*. In production it is computed from what has arrived so far. For training it is computed months later, when everything is known, and it is easy to count too much:

- **The future.** Joining on the date counts the rest of the day, including the order being predicted.
- **Late arrivals.** A phone without signal reports a delivery hours afterwards. It had happened before the order, but nobody knew.

The model then looks better offline than it will ever be live.

## How it works

```mermaid
flowchart LR
    e["Events<br>happened_at, arrived_at"] --> l["Event log<br>(DuckDB)"]
    l --> q["One query, two clocks<br>window_end, known_by"]
    q -->|"moment of each order"| t["Training rows"]
    q -->|"cutoff of each run"| o["Online store<br>(SQLite)"]
    q -->|"past cutoffs"| b["Backfill<br>(Parquet)"]
    o --> m["Model"]
    o --> s["Log of served values"]
    s -. "compared exactly" .-> q
```

- **One rule:** an event counts only if it happened *and* arrived strictly before the moment asked about.
- Training, serving and backfill use the same SQL. Only the two clocks differ.
- The online store is refreshed by runs, so it is a little old by design. A run becomes visible all at once, and expires if the next ones stop.
- The offline store can answer *as known* or *as served*, meaning what the model would have read, old values included.
- Feature definitions have versions. A changed definition under an old version is refused.

![One order on two time axes. The same-day table counts twelve deliveries nobody knew about yet](docs/media/two-clocks.png)

## Results

**What a wrong join costs.** One simple model per join, in 20 invented worlds. "Live" means the 14 days after training, using what the online store would have served. Mean over worlds, with a 95% interval.

<!-- table:leak -->
| Training join | AUC claimed offline | AUC on later live orders | Claim too high by |
| --- | ---: | ---: | ---: |
| Same-day table | 0.808 (0.803 to 0.813) | 0.664 (0.658 to 0.670) | +0.141 (+0.136 to +0.146) |
| Event time only | 0.715 (0.708 to 0.723) | 0.710 (0.705 to 0.716) | +0.005 (+0.004 to +0.006) |
| **Known at that moment** | 0.712 (0.705 to 0.720) | 0.710 (0.705 to 0.716) | +0.002 (+0.001 to +0.002) |
| **As served** | 0.710 (0.703 to 0.718) | 0.710 (0.705 to 0.716) | 0.000 (0.000 to 0.000) |
| Previous-day table | 0.636 (0.629 to 0.644) | 0.655 (0.646 to 0.664) | −0.019 (−0.026 to −0.012) |
<!-- end -->

- The same-day table claims the best score and delivers one of the worst. Live it is barely better than the previous day's table, which is honest but coarse.
- Ignoring arrival time inflated the claim by only 0.005 here, and that model was as good live as the honest one. The mistake is real but was cheap on this data.
- Even *known* claims slightly too much, because the online store is up to 15 minutes old. Only *as served* claims what it gets.

**Do serving and training agree?** A week was replayed through the real store, and every served value was logged and compared exactly.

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

The first column of differences is the promise, and it held. The second is the price of runs. The third is what a join on event time alone would have trained on. A difference can be tiny: any one of four values that is not identical counts.

**Speed**, on 1 million events:

<!-- table:work -->
| Work | This store | Simpler way | What that is | Faster by |
| --- | ---: | ---: | ---: | ---: |
| 100,000 training rows, courier view | 0.14 (0.14 to 0.14) s | 0.16 (0.16 to 0.16) s | plain SQL join | 1.2× |
| 100,000 training rows, kitchen view | 0.40 (0.39 to 0.41) s | 1.47 (1.47 to 1.48) s | plain SQL join | 3.7× |
| Backfill, 7 days of hourly runs | 0.36 (0.35 to 0.36) s | 0.40 (0.39 to 0.40) s | every courier at every run | 1.1× |
| Backfill, 30 days of hourly runs | 1.11 (1.10 to 1.12) s | 1.51 (1.50 to 1.54) s | every courier at every run | 1.4× |
| One run, 15 minutes of new events | 17 (15 to 19) ms | 30 (28 to 30) ms | every courier | 1.8× |
<!-- end -->

An online read takes about 7 µs. Computing the same features on request from an indexed table takes about 23 µs for 15 events in the window and 134 µs for 225. So at this size, storing the values ahead of time is **not needed for speed**. It pays off with busier entities or longer windows.

The timings come from a shared laptop with other work running. Methods and details: [docs/benchmarks.md](docs/benchmarks.md).

## What was tested

64 automated tests. The main ones compare the store with a deliberately slow version that looks at every event for every row, on hundreds of random histories full of ties, exact window edges, late and out-of-order events.

| Attempt to break it | Result |
|---|---|
| Events in the same second as the order, on either clock | Never counted |
| Events that arrive later, in any amount | No *known* answer changes. The same test shows *event time only* does change |
| A phone sends its events twice, in another order | Nothing changes |
| A phone whose clock is ahead | The event waits until its time has come |
| Crash in the middle of publishing | Readers keep the previous run, complete |
| Two jobs publish at the same time | The slower one is refused |
| The job stops | Values expire and the read says so |
| An event claims it arrived in the past | Refused, because training rows would change |
| Someone edits a value in the online store | The check on served values finds it |
| Backfill now or a month later, in any chunks | The same rows as the live runs |
| 23 bugs planted in the code, one at a time | All 23 caught, after a clean control run |

## Design trade-offs

| Choice | Gains | Costs |
|---|---|---|
| One SQL query for everything | Training and serving cannot drift apart | Every run asks the event log |
| Strictly before, on both clocks | Ties have one safe answer | A true event in the same second is missed |
| Integer values only | Served and offline values can be compared exactly | Store cents and seconds, not fractions |
| Runs instead of updating on every event | Whole, repeatable versions of the data | Values are old by up to one interval |
| One writer, two embedded databases | No servers to run; short enough to read | Does not scale beyond one machine |

## Limitations

- One machine and one writer. There is no replication and no access control.
- The size of the leak depends on the invented data. Only the direction carries over to other systems.
- Lateness here is random. If bad deliveries were also reported late, ignoring arrival time could cost much more.
- Events cannot be corrected or deleted, and there are no features computed from the request itself.
- "As served" assumes a run is committed in the second it is stamped with. The check on served values would report a slower one.

General queries over two time axes are the subject of a related project, [Bitemporal Engine](https://github.com/sankrantisrikar/bitemporal-engine).

## Commands

| Command | What it runs |
|---|---|
| `make demo` | Install and open the app |
| `make test` | All tests; browser tests are skipped if no browser is installed |
| `make lint` | Code check, and that the tables here match the result files |
| `make bench` | Leak, consistency and speed: about 5 minutes |
| `make mutants` | Plant 23 bugs and see whether the tests notice |
| `make record` | Re-record the video, screenshot and replay |

`featurestore/` is the store and the page, `tests/oracle.py` the slow version, `bench/` the experiments, `results/` their output. Also: [design decisions](docs/decisions.md) and an [interview guide](docs/interview.md).

Using it from Python:

```python
from featurestore import Feature, FeatureStore, Source, View

deliveries = Source("deliveries", entities=("courier",), values=("was_late",))
courier = View("courier", 1, deliveries, "courier", (Feature("late_share_24h", "mean", 86400, "was_late"),), ttl=3600)

store = FeatureStore("my-store")
store.register(courier)
store.ingest(deliveries, {"event_id": ["a"], "happened_at": [1000], "courier": ["ana"], "was_late": [1]}, arrived_at=1200)
store.materialize(courier, now=1300)
store.serve("order-1", [courier], {"courier": "ana"}, now=1400)["courier:v1"].values   # (1.0,)
store.training_set([courier], {"courier": ["ana", "ana"]}, [1100, 1300]).rows          # [(None,), (1.0,)]
```

## Credits and license

Built by Srikar Sankranti with substantial help from Claude, Anthropic's AI model, which wrote much of the code, tests and documentation under my direction.

The code is under the [MIT License](LICENSE).

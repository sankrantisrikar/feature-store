# Design decisions

Sections 1 to 9 were written before any code or result existed. Later changes are listed at the end, with the reason.

## 1. The question

A model that predicts "will this order be late?" uses features such as *share of this courier's orders that were late in the
last 24 hours*. In training, that number is computed months afterwards, when everything is known. In production it is
computed at once, from what has arrived so far. If the two differ, the offline score describes a model nobody can run.

**Guarantee: a training row sees only what was known at its moment.**

## 2. Two times on every event

| Time | Meaning | Who sets it |
|---|---|---|
| `happened_at` | when the delivery was finished | the courier's phone |
| `arrived_at` | when the store received the event | the store, on ingestion |

A phone without signal sends its events hours later. Then "happened before the order" and "known before the order" are
different questions. Many joins only ask the first one.

Times are whole seconds. Ties are therefore common, which is useful for testing.

## 3. One rule for "before"

**Known at `t` means strictly before `t`, on both clocks.** An event with the same second as the question does not count,
because nobody can say which came first. The same strict rule applies to reading a published run.

A window of length `W` asked at `t` holds events with `t − W <= happened_at < t`.

It follows that an event counts from `max(happened_at, arrived_at)` until `happened_at + W`. Those two moments are the only
times a feature can change. Materialization and backfill both use this.

## 4. One query, two clocks

Every answer comes from the same SQL. It takes `window_end` (where the window ends) and `known_by` (the arrival limit):

| Answer | `window_end` | `known_by` | Honest? |
|---|---|---|---|
| **known** | the moment `t` | `t` | yes: the freshest honest answer |
| **served** | cutoff of the last run published before `t` | the same cutoff | yes: what the online store returned |
| **event time only** | `t` | no limit | no: counts events that had not arrived |
| **same-day table** | end of the day of `t` | no limit | no: counts the future, including the order itself |
| **previous-day table** | start of the day of `t` | the same | yes, but coarse |

The last three exist only as things to compare with. One code path cannot disagree with itself; the tests compare it with an
independent, naive version that scans every event for each row.

## 5. The consistency model

- A **run** has a cutoff `m` and is published at `p >= m`. It holds every entity's value at `(m, m)`.
- A read at `t` returns the last run with `p < t`. All rows of a run become visible together (one SQLite transaction).
- So the online store is **stale by design**, by up to the interval plus the job time. It is never partly updated.
- **Time to live:** if `t − m > ttl`, the read returns nothing and says "expired". A stopped job must not look like fresh data.
- **Promise:** a served value always equals the offline *served* answer, exactly, with no tolerance. That can be exact
  because event values are integers: sums of floats depend on the order of addition.
- **Not promised:** that a served value equals *known*. The difference is staleness, and we measure it.

## 6. Why old answers never change

The event log is append-only and the store's clock never goes back: nothing may arrive, run or publish earlier than the
latest thing recorded. So every event that arrives later is outside the answer for any earlier `t`. Asking about a moment
the clock has not reached is refused, since that answer could still change.

Backfills are deterministic for the same reason. They can run today or next month, in any chunks, and give the same rows.

## 7. Definitions and versions

A view is a source, an entity column, a list of windowed aggregates (`count`, `sum`, `mean`, `min`, `max`, `last`) and a time
to live. Its hash covers everything that affects a value. Registering a different definition under an existing name and
version is refused; make a new version, which runs beside the old one. A training set records versions, hashes and answer type.

## 8. Storage

DuckDB holds the event log: range joins over many rows are what it is for. SQLite holds the online rows and the list of runs:
point reads and transactions are what it is for. The list of runs lives beside the rows it published, in the same
transaction, so a crash cannot leave a published run unrecorded.

There is one writer. No Kafka, no Redis, no separate streaming path: a run every minute is how updates reach the online store.

## 9. Experiments fixed in advance

**Leak.** Invented courier data, 20 random worlds. Per world: 1 week of warm-up, 4 weeks of offline data (the last week of it
is the holdout), then 2 weeks of "live" orders scored with served values. One logistic regression per join. We report the AUC
each join *claims* on its holdout and the AUC the same model *gets* live. Expected: the same-day table claims most and gets
least; event time only is slightly inflated; *known* and *served* claim about what they get. The size of the effect
depends on the invented data, so only its direction says anything about other systems.

**Consistency.** Replay a week through the real store, log each served value, and compare it with each offline answer, for
several shares of late events and run intervals. Expected: 0 mismatches against *served*; more against the others as events
get later or runs rarer.

**Speed.** Online read against computing on request; a run that recomputes only changed entities against recomputing all; a
sparse backfill against a full grid; the training join against a plain SQL join and against scanning per row.

## Out of scope

Distributed storage, many writers, features computed from the request itself, deleting or correcting an event, access
control. General bitemporal queries are the subject of the related Bitemporal Engine project.

---

# Changes made after the first results

| Change | Why |
|---|---|
| An event that arrives after its window has passed no longer marks the entity as changed | The property test found that a backfill done later wrote extra rows, which a live run would not have. The values were right, but the rows depended on when the backfill ran |
| The leak table compares each claim with served values on the *same* holdout orders | Two different weeks are not equally hard. Comparing the claim with the later weeks mixed that in |
| The serving test uses delays that match no window, and reads after every run | A planted bug passed it by coincidence. See the end of [benchmarks.md](benchmarks.md) |

No setting of the invented data, the model or the joins was changed after seeing a result.

## Smaller choices

- **The online store keeps two rows per entity.** Within the second of a publish, a read must give the same answer as the
  offline store. Keeping the previous row makes a read depend only on its time.
- **Serving moves the store's clock.** Otherwise a run could later be published with a time before a read that did not see it.
- **A re-sent event is ignored by its id,** even if its content differs. Corrections are out of scope.
- **The backfill is not needed for correct training rows,** since any moment can be asked directly. It is for reading the same
  history many times, or for a version that never ran live.
- **The demo's courier** is the one with the most deliveries reported over an hour late, and the first order shown is the first
  one of the day where all four answers differ. Both are chosen to make the difference visible, not to be typical.
- **The demo page never computes a feature.** It colours the dots; a browser test checks that they add up to the store's value
  for every order, courier and answer.
- **Dependencies:** DuckDB and NumPy to run. The logistic regression is written out, about 20 lines, to avoid a third.

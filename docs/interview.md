# Interview guide

## In one minute

A feature store computes model inputs twice: long ago data for training, and right now for serving. If the two disagree, the
offline score is wrong. I keep two times on every event, when it happened and when it arrived, and answer every question with
one query that respects both. The tests compare it with a naive scan. On invented data a common shortcut, joining on the date,
claimed an AUC of 0.81 and got 0.66 live; the correct join claimed 0.71 and got 0.71.

## Code to know

| Read this | Be able to explain |
|---|---|
| `answer_sql` in `featurestore/offline.py` | Both conditions, why they are strict, and why two blocks are always enough |
| `changed_sql` in the same file | The only two moments when an event can change a value |
| `OnlineStore.publish` in `featurestore/online.py` | What one transaction protects, and the three reasons to refuse |
| `OnlineStore.read` | Why the previous row is kept |
| `FeatureStore._served` in `featurestore/store.py` | How offline finds what a model read at a past moment |
| `tests/oracle.py` | Why the slow version shares no code with the store |
| `one_world` in `bench/leak.py` | Which orders train, claim and go live, and which are left out |

## Likely questions

**Why is an event in the same second not counted?** Nobody can say which came first. Missing a true event costs a little;
counting a future one breaks the guarantee.

**What consistency do you promise?** A read at `t` returns the last run published before `t`, whole. It may be old, by the
interval plus the job time. The same value can be recomputed offline exactly.

**Why does an old training row never change?** The log is append-only and its clock never goes back, so anything new arrives
after the moment asked about. That is why backdated arrivals are refused.

**Why only integers?** Adding floats in another order can change the last digit. Then "equal" needs a tolerance, and a
tolerance hides bugs.

**Is the online store needed?** Not for speed at this size: computing on request takes well under a millisecond. It
separates serving from the event log and gives whole versions that can be repeated.

**Is ignoring arrival time a serious mistake?** Here it inflated AUC by 0.005 and did no harm live. In my data lateness is
random. If it depended on the outcome, I would expect more.

**What would you change for production?** A log such as Kafka for ingestion, a server for online reads, partitions by entity,
corrections as new events, and alerts on the mismatch rate and on expired reads.

## Answer these without help

1. An event happened at 10:00 and arrived at 14:00. The window is 5 hours. For which moments does it count, and which runs
   must rewrite this entity? What if it arrived at 16:00?
2. The *known* join still claimed slightly more than it got. Why, and which join would you train on?
3. The same-day model did about as well live as the previous-day one. What does that say about where its loss comes from? What
   experiment would separate the two causes?

## Resume bullets

- Built a feature store (DuckDB, SQLite, Python) with point-in-time joins over event and arrival time, versioned definitions,
  atomic materialization and deterministic backfill; 150,612 served values matched the offline answer exactly, and tests
  caught all 23 planted bugs.
- Measured the cost of training-data leakage over 20 simulated worlds: a same-day join claimed 0.81 AUC but reached 0.66 on
  later orders, while the point-in-time join claimed 0.71 and reached 0.71.

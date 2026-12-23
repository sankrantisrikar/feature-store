"""Time the store against simpler ways to get the same values. Every pair is checked to give equal answers.

  python -m bench.speed
"""
import json
import sqlite3
import tempfile
import time
from pathlib import Path

import numpy as np

from bench.common import Recorder, loaded_store
from featurestore import FeatureStore
from featurestore.definitions import DAY, HOUR, MINUTE, View
from featurestore.offline import answer_sql, feature_sql
from featurestore.world import COURIER, DELIVERIES, KITCHEN, START, VIEWS, World, make_world
from tests.oracle import Event, answer

DAYS, PER_DAY, COURIERS, KITCHENS = 90, 11_200, 5000, 50
READS, REPEATS = 5000, 7


def spread(seconds: list[float], unit: float = 1000) -> dict:
    p50, p95, p99 = np.quantile(np.array(seconds) * unit, [0.5, 0.95, 0.99])
    return {"p50": round(float(p50), 4), "p95": round(float(p95), 4), "p99": round(float(p99), 4), "n": len(seconds)}


def middle(seconds: list[float]) -> dict:
    return {"median": round(float(np.median(seconds)), 4), "min": round(min(seconds), 4),
            "max": round(max(seconds), 4), "n": len(seconds)}


def timed(function, *args) -> tuple[float, object]:
    started = time.perf_counter()
    result = function(*args)
    return time.perf_counter() - started, result


# --- one read at request time ---

def raw_events(world: World, path: Path) -> sqlite3.Connection:
    """The strongest simple alternative: raw events in SQLite, indexed, and features computed on request."""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE e (courier TEXT, kitchen TEXT, happened_at INT, arrived_at INT, seconds_late INT, "
               "was_late INT, seq INTEGER)")
    order = np.argsort(world.arrived_at, kind="stable")
    db.executemany("INSERT INTO e VALUES (?, ?, ?, ?, ?, ?, ?)", zip(
        world.courier[order], world.kitchen[order], world.happened_at[order].tolist(), world.arrived_at[order].tolist(),
        world.seconds_late[order].tolist(), world.was_late[order].tolist(), range(len(order)), strict=True))
    for entity in ("courier", "kitchen"):
        db.execute(f"CREATE INDEX by_{entity} ON e ({entity}, happened_at)")
    db.commit()
    return db


def compute_on_request(db: sqlite3.Connection, view: View, entity: str, now: int) -> tuple:
    rows = db.execute(f"SELECT happened_at, seq, was_late, seconds_late FROM e WHERE {view.entity} = ? "
                      "AND happened_at >= ? AND happened_at < ? AND arrived_at < ?",
                      (entity, now - view.longest_window, now, now)).fetchall()
    values = []
    for feature in view.features:
        inside = [row for row in rows if row[0] >= now - feature.window]
        column = [row[2 if feature.column == "was_late" else 3] for row in inside]
        if feature.aggregate == "count":
            values.append(len(inside))
        elif not inside:
            values.append(None)
        elif feature.aggregate == "mean":
            values.append(sum(column) / len(column))
        else:
            values.append(max(inside)[3] if feature.aggregate == "last" else max(column))
    return tuple(values)


def reads(store: FeatureStore, world: World, now: int, folder: Path) -> dict:
    db = raw_events(world, folder / "raw.sqlite")
    rng = np.random.default_rng(1)
    result = {}
    for view in VIEWS:
        store.materialize(view, now)
    for view, count in ((COURIER, COURIERS), (KITCHEN, KITCHENS)):
        asked = [f"{view.entity}-{i + 1:02d}" for i in rng.integers(0, count, READS)]
        times = {"online": [], "raw_sqlite": [], "duckdb": [], "serve_and_log": []}
        for i, entity in enumerate(asked):
            seconds, [got] = timed(store.online.read, view, [entity], now + 1)
            times["online"].append(seconds)
            seconds, want = timed(compute_on_request, db, view, entity, now)
            times["raw_sqlite"].append(seconds)
            assert got.values == want
            if i % 25 == 0:
                seconds, [want] = timed(store.offline.values_at, view, [entity], [now], [now])
                times["duckdb"].append(seconds)
                assert got.values == want
        for i, entity in enumerate(asked):
            times["serve_and_log"].append(timed(store.serve, f"r{i}", [view], {view.entity: entity}, now + 1)[0])
        inside = np.median([window_size(db, view, e, now) for e in asked[:500]])
        result[view.name] = {"median_events_in_window": float(inside),
                             "milliseconds": {name: spread(t) for name, t in times.items()}}
        print(view.name, result[view.name], flush=True)
    db.close()
    return result


def window_size(db: sqlite3.Connection, view: View, entity: str, now: int) -> int:
    return db.execute(f"SELECT count(*) FROM e WHERE {view.entity} = ? AND happened_at >= ? AND happened_at < ?",
                      (entity, now - view.longest_window, now)).fetchone()[0]


# --- one run ---

def runs(store: FeatureStore, world: World, now: int) -> dict:
    """Alternate normal runs with runs that recompute everything, 15 minutes apart from midday on."""
    order = np.argsort(world.arrived_at, kind="stable")
    times = {"changed_only": [], "everything": []}
    rows = {"changed_only": [], "everything": []}
    for i in range(1, 2 * REPEATS + 1):
        name = "changed_only" if i % 2 else "everything"
        start, end = now + (i - 1) * 15 * MINUTE, now + i * 15 * MINUTE
        arrived = order[(world.arrived_at[order] > start) & (world.arrived_at[order] < end)]
        store.ingest(DELIVERIES, world.events(arrived), world.arrived_at[arrived])
        seconds, run = timed(store.materialize, COURIER, end, None, name == "everything")
        times[name].append(seconds)
        rows[name].append(len(run.entities))
    return {name: {"seconds": middle(times[name]), "median_entities": float(np.median(rows[name]))} for name in times}


# --- a month of history ---

def full_grid(store: FeatureStore, view: View, cutoffs: list[int], target: Path) -> int:
    """The simple backfill: every entity at every cutoff."""
    store.offline.run(f"""CREATE OR REPLACE TEMP TABLE grid AS
        SELECT row_number() OVER () AS question, entity, cutoff AS window_end, cutoff AS known_by
        FROM (SELECT DISTINCT {view.entity} AS entity FROM deliveries), cutoffs""",
                      cutoffs={"cutoff": np.array(cutoffs)})
    [(rows,)] = store.offline.run(f"""COPY (SELECT * EXCLUDE (question) FROM ({answer_sql(view, "grid")})
        ORDER BY window_end, entity) TO '{target}' (FORMAT parquet)""")
    return rows


def backfills(store: FeatureStore, folder: Path) -> dict:
    result = {}
    for days in (7, 30):
        cutoffs = list(range(START + (DAYS - days) * DAY, START + DAYS * DAY, HOUR))
        times = {"changed_only": [], "full_grid": []}
        for i in range(3):
            out = folder / f"backfill-{days}-{i}"
            seconds, sparse = timed(store.offline.backfill, COURIER, cutoffs, out)
            times["changed_only"].append(seconds)
            grid_file = folder / f"grid-{days}.parquet"
            seconds, full = timed(full_grid, store, COURIER, cutoffs, grid_file)
            times["full_grid"].append(seconds)
        size = {"changed_only": sum(f.stat().st_size for f in out.glob("*.parquet")),
                "full_grid": grid_file.stat().st_size}
        rng = np.random.default_rng(2)
        entities = [f"courier-{i + 1:02d}" for i in rng.integers(0, COURIERS, 2000)]
        at = [int(t) for t in rng.choice(cutoffs, 2000)]
        assert store.offline.read_backfill(COURIER, out, entities, at) == store.offline.values_at(
            COURIER, entities, at, at)
        result[f"{days} days"] = {"cutoffs": len(cutoffs), "rows": {"changed_only": sparse, "full_grid": full},
                                  "seconds": {k: middle(v) for k, v in times.items()},
                                  "megabytes": {k: round(v / 1e6, 1) for k, v in size.items()}}
        print(days, result[f"{days} days"], flush=True)
    return result


# --- training rows ---

def plain_join(store: FeatureStore, view: View, entities: list[str], at: list[int]) -> list[tuple]:
    """The join most people would write first: match on the entity, filter on time."""
    columns = ", ".join(f'{feature_sql(f)} AS "{f.name}"' for f in view.features)
    rows = store.offline.run(f"""
        SELECT q.question, {columns}
        FROM questions q LEFT JOIN deliveries e ON e.{view.entity} = q.entity
         AND e.happened_at >= q.window_end - {view.longest_window} AND e.happened_at < q.window_end
         AND e.arrived_at < q.known_by
        GROUP BY q.question ORDER BY q.question""", questions={
            "question": np.arange(len(at)), "entity": np.array(entities, dtype=object),
            "window_end": np.array(at), "known_by": np.array(at)})
    return [tuple(0 if v is None and f.aggregate == "count" else v for v, f in zip(row[1:], view.features, strict=True))
            for row in rows]


def training(store: FeatureStore, world: World) -> dict:
    rng = np.random.default_rng(3)
    chosen = np.sort(rng.choice(np.flatnonzero(world.placed_at >= START + 7 * DAY), 100_000, replace=False))
    order = np.argsort(world.arrived_at, kind="stable")
    result = {}
    for view, entity in ((COURIER, world.courier), (KITCHEN, world.kitchen)):
        names, at = entity[chosen].tolist(), world.placed_at[chosen].tolist()
        times = {"this_store": [], "plain_join": []}
        for _ in range(3):
            seconds, ours = timed(store.offline.values_at, view, names, at, at)
            times["this_store"].append(seconds)
            seconds, plain = timed(plain_join, store, view, names, at)
            times["plain_join"].append(seconds)
            assert ours == plain
        column = view.features[1].column
        assert column == "was_late"
        events = [Event(str(i), entity[i], int(world.happened_at[i]), int(world.arrived_at[i]), 0) for i in order]
        counts_only = View(view.name, view.version, view.source, view.entity, view.features[:1], view.ttl)
        seconds, scanned = timed(lambda v=counts_only, e=events, n=names, a=at: [
            answer(v, e, n[i], a[i], a[i])[0] for i in range(20)])
        assert scanned == [row[0] for row in ours[:20]]
        result[view.name] = {"rows": len(at), "seconds": {k: middle(v) for k, v in times.items()},
                             "scan_every_event": {"rows": 20, "features": 1, "seconds": round(seconds, 2),
                                                  "seconds_per_row": round(seconds / 20, 4)}}
        print(view.name, json.dumps(result[view.name]), flush=True)
    return result


def main() -> None:
    recorder = Recorder("speed")
    world = make_world(1, DAYS, couriers=COURIERS, kitchens=KITCHENS, per_day=PER_DAY)
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        loading, store = timed(loaded_store, world, str(folder / "store"))
        body = {"data": "synthetic", "events": len(world.placed_at), "days": DAYS, "couriers": COURIERS,
                "kitchens": KITCHENS, "load_seconds": round(loading, 2)}
        body["training"] = training(store, world)
        body["backfill"] = backfills(store, folder)
        store.close()
        midday = START + (DAYS - 1) * DAY + 13 * HOUR
        before = world.where(world.arrived_at < midday)
        store = loaded_store(before, str(folder / "midday"))
        body["reads"] = reads(store, before, midday, folder)
        body["runs"] = runs(store, world, midday)
        print(body["runs"])
        store.close()
    recorder.save(body)


if __name__ == "__main__":
    main()

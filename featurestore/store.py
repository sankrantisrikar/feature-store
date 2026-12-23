"""The feature store: takes events in, publishes runs, serves models, and builds training rows."""
from __future__ import annotations

import json
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .definitions import DAY, Source, View
from .offline import NO_LIMIT, OfflineStore
from .online import Answer, OnlineStore, Refused, Run, answer_for

HONEST = ("known", "served", "previous_day")
MISLEADING = ("event_time", "same_day")  # kept only to show what they cost
ANSWERS = HONEST + MISLEADING


@dataclass(frozen=True)
class TrainingSet:
    names: list[str]
    rows: list[tuple]
    about: dict  # what is needed to build the same rows again


@dataclass(frozen=True)
class Check:
    compared: int
    different: list[dict]

    @property
    def rate(self) -> float:
        return len(self.different) / self.compared if self.compared else 0.0


class FeatureStore:
    def __init__(self, folder: str | Path | None = None) -> None:
        if folder is not None:
            Path(folder).mkdir(parents=True, exist_ok=True)
        self.offline = OfflineStore(Path(folder) / "events.duckdb" if folder else ":memory:")
        self.online = OnlineStore(Path(folder) / "online.sqlite" if folder else ":memory:")

    def close(self) -> None:
        self.offline.close()
        self.online.close()

    def register(self, view: View) -> None:
        self.online.define(f"source {view.source.name}", json.dumps(asdict(view.source), sort_keys=True))
        self.online.define(f"view {view.key}", view.fingerprint)
        self.offline.add_source(view.source)

    # --- events in ---

    def ingest(self, source: Source, events: dict[str, Sequence], arrived_at: int | Sequence[int]) -> int:
        """Append events and return how many were new. `arrived_at` is the store's time, never the sender's."""
        count = len(events["event_id"])
        if not count:
            return 0
        arrivals = np.broadcast_to(np.asarray(arrived_at, dtype=np.int64), (count,)).copy()
        happened = np.asarray(events["happened_at"], dtype=np.int64)
        if (np.diff(arrivals) < 0).any():
            raise Refused("Events must be given in the order they arrived.")
        if happened.min() < 0:
            raise Refused("Times are seconds since 1970 and cannot be negative.")
        if arrivals[0] < self.online.now():
            raise Refused(f"The store's clock is at {self.online.now()}; an event cannot arrive at {arrivals[0]}. "
                          "Accepting this would change answers already given.")
        columns = {"happened_at": happened, "arrived_at": arrivals}
        for name in ("event_id", *source.entities):
            columns[name] = np.array(events[name], dtype=object)
        for name in source.values:
            columns[name] = whole_numbers(name, events[name])
        self.online.advance(int(arrivals[-1]))
        return self.offline.append(source, columns)

    # --- offline to online ---

    def prepare(self, view: View, cutoff: int, everything: bool = False) -> Run:
        """Compute a run. Normally only entities that can have changed since the last run."""
        last = self.online.last_run(view)
        after = last[1] if last else None
        if after is not None and cutoff <= after:
            raise Refused(f"The last run already covers everything before {after}.")
        self.online.advance(cutoff)
        entities = self.offline.entities(view, cutoff) if everything else self.offline.changed(view, cutoff, after)
        times = [cutoff] * len(entities)
        return Run(view, cutoff, after, entities, self.offline.values_at(view, entities, times, times))

    def materialize(self, view: View, now: int, published_at: int | None = None, everything: bool = False) -> Run:
        run = self.prepare(view, now, everything)
        self.online.publish(run, now if published_at is None else published_at)
        return run

    # --- serving ---

    def serve(self, request: str, views: Sequence[View], keys: dict[str, str], now: int) -> dict[str, Answer]:
        """Features for one prediction. What was served is logged, so it can be checked later."""
        answers = {}
        for view in views:
            entity = keys[view.entity]
            [answer] = self.online.read(view, [entity], now)
            self.online.log(request, view, entity, now, answer)
            answers[view.key] = answer
        return answers

    # --- training ---

    def lookup(self, view: View, entities: Sequence[str], times: Sequence[int], answer: str = "known") -> list[Answer]:
        """Values at past moments. See docs/decisions.md for what each answer means."""
        if answer not in ANSWERS:
            raise Refused(f"Unknown answer '{answer}'. Choose one of {', '.join(ANSWERS)}.")
        times = [int(t) for t in times]
        now = self.online.now()
        if answer in HONEST and times and max(times) > now:
            raise Refused(f"The store's clock is at {now}. The answer for {max(times)} could still change.")
        if answer == "served":
            return self._served(view, entities, times)
        at, known_by = {
            "known": (times, times),
            "event_time": (times, [NO_LIMIT] * len(times)),
            "same_day": ([(t // DAY + 1) * DAY for t in times], [NO_LIMIT] * len(times)),
            "previous_day": ([t // DAY * DAY for t in times],) * 2,
        }[answer]
        return [Answer(values, "fresh", None) for values in self.offline.values_at(view, entities, at, known_by)]

    def _served(self, view: View, entities: Sequence[str], times: list[int]) -> list[Answer]:
        runs = self.online.runs(view)
        published = [p for p, _ in runs]
        visible = [bisect_left(published, t) - 1 for t in times]  # the last run published strictly before t
        cutoffs = [runs[i][1] if i >= 0 else None for i in visible]
        asked = [c or 0 for c in cutoffs]
        values = self.offline.values_at(view, entities, asked, asked)
        return [answer_for(view, c, t, v) for c, t, v in zip(cutoffs, times, values, strict=True)]

    def training_set(self, views: Sequence[View], keys: dict[str, Sequence[str]], times: Sequence[int],
                     answer: str = "known") -> TrainingSet:
        """Features of all views side by side, one row per moment."""
        parts = [self.lookup(view, keys[view.entity], times, answer) for view in views]
        rows = [tuple(v for part in row for v in part.values) for row in zip(*parts, strict=True)]
        about = {"answer": answer, "clock": self.online.now(), "views": {v.key: v.fingerprint for v in views}}
        return TrainingSet([f"{v.name}.{name}" for v in views for name in v.names], rows, about)

    # --- did serving and training agree? ---

    def check_served(self, view: View, answer: str = "served") -> Check:
        """Compare every logged value with an offline answer, exactly. Against 'served', any difference is a fault."""
        logged = self.online.logged(view)
        expected = self.lookup(view, [row[1] for row in logged], [row[2] for row in logged], answer)
        different = [
            {"request": request, "entity": entity, "asked_at": asked_at, "status": status, "served": values,
             "expected": want.values}
            for (request, entity, asked_at, status, values), want in zip(logged, expected, strict=True)
            if values != want.values]
        return Check(len(logged), different)


def whole_numbers(name: str, values: Sequence) -> np.ndarray:
    array = np.asarray(values)
    if array.dtype.kind not in "iub":
        raise Refused(f"Column '{name}' must hold whole numbers. Store cents or seconds, not fractions.")
    return array.astype(np.int64)

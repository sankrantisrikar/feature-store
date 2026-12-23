"""The same answers, computed the slow and obvious way: for every question, look at every event.

Shares no code with the store except the definitions. The tests and the benchmark use it.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    id: str
    entity: str
    happened_at: int
    arrived_at: int
    value: int


def feature_value(feature, events, entity, at, known_by):
    counted = []
    for position, e in enumerate(events):  # events are in arrival order
        if e.entity == entity and at - feature.window <= e.happened_at < at and e.arrived_at < known_by:
            counted.append((e.happened_at, position, e.value))
    values = [value for _, _, value in counted]
    if feature.aggregate == "count":
        return len(values)
    if feature.aggregate == "sum":
        return sum(values)
    if not values:
        return None
    if feature.aggregate == "mean":
        return sum(values) / len(values)
    if feature.aggregate == "min":
        return min(values)
    if feature.aggregate == "max":
        return max(values)
    return max(counted)[2]  # last: latest to happen, then latest to arrive


def answer(view, events, entity, at, known_by):
    return tuple(feature_value(f, events, entity, at, known_by) for f in view.features)


def served(view, events, runs, entity, now):
    """`runs` is a list of (published_at, cutoff)."""
    visible = [run for run in runs if run[0] < now]
    if not visible:
        return (None,) * len(view.features)
    _, cutoff = max(visible)
    if now - cutoff > view.ttl:
        return (None,) * len(view.features)
    return answer(view, events, entity, cutoff, cutoff)

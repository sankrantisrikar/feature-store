from dataclasses import replace

import pytest

from featurestore import Feature, Source, View
from featurestore.definitions import HOUR, DefinitionError
from featurestore.online import Refused
from tests.helpers import SOURCE, VIEW, columns, ingest, new_store
from tests.oracle import Event

EVENT = Event("e1", "ana", 10 * HOUR, 10 * HOUR, 60)


def test_a_changed_definition_needs_a_new_version():
    store = new_store([EVENT])
    changed = replace(VIEW, features=(replace(VIEW.features[0], window=6 * HOUR), *VIEW.features[1:]))
    with pytest.raises(Refused, match="new version"):
        store.register(changed)
    store.register(VIEW)  # the same definition again is fine
    store.register(replace(changed, version=2))


def test_two_versions_run_side_by_side():
    store = new_store([EVENT])
    second = replace(VIEW, version=2, features=(Feature("count_1h", "count", HOUR),))
    store.register(second)
    store.materialize(VIEW, 12 * HOUR)
    store.materialize(second, 12 * HOUR)
    served = store.serve("r", [VIEW, second], {"courier": "ana"}, 13 * HOUR)
    assert served["courier:v1"].values[0] == 1 and served["courier:v2"].values == (0,)


def test_every_part_that_affects_a_value_changes_the_fingerprint():
    first = VIEW.features[1]
    others = [replace(VIEW, ttl=1), replace(VIEW, features=VIEW.features[::-1])]
    others += [replace(VIEW, features=(replace(first, **change),)) for change in
               ({}, {"window": 1}, {"aggregate": "max"}, {"name": "other"})]
    assert len({v.fingerprint for v in [VIEW, *others]}) == len(others) + 1


@pytest.mark.parametrize("build", [
    lambda: Feature("x", "median", HOUR, "seconds_late"),
    lambda: Feature("x", "sum", HOUR),
    lambda: Feature("x", "count", 0),
    lambda: Feature('x"; DROP TABLE deliveries; --', "count", HOUR),
    lambda: Source("deliveries", ("seq",), ()),
    lambda: Source("deliveries", ("courier",), ("courier",)),
    lambda: View("v", 1, SOURCE, "kitchen", VIEW.features, HOUR),
    lambda: View("v", 1, SOURCE, "courier", (Feature("x", "sum", HOUR, "tips"),), HOUR),
    lambda: View("v", 1, SOURCE, "courier", (), HOUR),
    lambda: replace(VIEW, ttl=0),
])
def test_bad_definitions_are_refused(build):
    with pytest.raises(DefinitionError):
        build()


def test_the_clock_cannot_go_back():
    store = new_store([EVENT])
    with pytest.raises(Refused, match="cannot arrive"):
        ingest(store, [Event("e2", "ana", 9 * HOUR, 9 * HOUR, 60)])
    with pytest.raises(Refused, match="go back"):
        store.materialize(VIEW, 9 * HOUR)


def test_a_served_read_moves_the_clock():
    store = new_store([EVENT])
    store.serve("r", [VIEW], {"courier": "ana"}, 12 * HOUR)
    with pytest.raises(Refused, match="go back"):
        store.materialize(VIEW, 11 * HOUR)


def test_the_future_cannot_be_asked_about():
    store = new_store([EVENT])
    for answer in ("known", "served", "previous_day"):
        with pytest.raises(Refused, match="still change"):
            store.lookup(VIEW, ["ana"], [10 * HOUR + 1], answer)
    with pytest.raises(Refused, match="Unknown answer"):
        store.lookup(VIEW, ["ana"], [10 * HOUR], "latest")


def test_fractions_are_refused():
    store = new_store()
    with pytest.raises(Refused, match="whole numbers"):
        store.ingest(SOURCE, {**columns([EVENT]), "seconds_late": [1.5]}, 10 * HOUR)


def test_training_rows_say_how_to_build_them_again():
    store = new_store([EVENT])
    store.online.advance(12 * HOUR)
    built = store.training_set([VIEW], {"courier": ["ana", "bo"]}, [11 * HOUR, 11 * HOUR])
    assert built.names[0] == "courier.count_5h" and [row[0] for row in built.rows] == [1, 0]
    assert built.about == {"answer": "known", "clock": 12 * HOUR, "views": {"courier:v1": VIEW.fingerprint}}

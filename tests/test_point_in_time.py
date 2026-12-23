"""Offline answers against a naive scan of every event, and the guarantee that old answers never change."""
from hypothesis import given, settings
from hypothesis import strategies as st

from featurestore.definitions import DAY, HOUR
from featurestore.offline import NO_LIMIT
from tests.helpers import COURIERS, VIEW, columns, event_logs, ingest, moments, new_store
from tests.oracle import Event, answer

END = 200 * HOUR
questions = st.lists(st.tuples(st.sampled_from(COURIERS), moments), min_size=1, max_size=12)


def ask(store, asked, kind):
    return [a.values for a in store.lookup(VIEW, [c for c, _ in asked], [t for _, t in asked], kind)]


@settings(max_examples=300, deadline=None)
@given(event_logs(), questions)
def test_every_answer_matches_a_scan_of_all_events(events, asked):
    store = new_store(events)
    store.online.advance(END)
    clocks = {"known": lambda t: (t, t), "event_time": lambda t: (t, NO_LIMIT),
              "same_day": lambda t: (t - t % DAY + DAY, NO_LIMIT), "previous_day": lambda t: (t - t % DAY, t - t % DAY)}
    for kind, clock in clocks.items():
        assert ask(store, asked, kind) == [answer(VIEW, events, courier, *clock(t)) for courier, t in asked], kind
    store.close()


@settings(max_examples=150, deadline=None)
@given(event_logs(), event_logs(), questions)
def test_nothing_that_arrives_later_changes_a_known_answer(events, later, asked):
    store = new_store(events)
    now = max([t for _, t in asked] + [e.arrived_at for e in events])
    store.online.advance(now)
    before = ask(store, asked, "known")
    ingest(store, [Event(f"later-{e.id}", e.entity, e.happened_at, now + e.arrived_at, e.value) for e in later])
    assert ask(store, asked, "known") == before
    store.close()


def test_a_late_event_changes_the_event_time_answer():
    """The check above can fail: the join that ignores arrival does rewrite history."""
    store = new_store([Event("on-time", "ana", 10 * HOUR, 10 * HOUR, 60)])
    store.online.advance(20 * HOUR)
    asked = [("ana", 12 * HOUR)]
    known, by_event_time = ask(store, asked, "known"), ask(store, asked, "event_time")
    assert known == by_event_time
    ingest(store, [Event("late", "ana", 11 * HOUR, 21 * HOUR, 900)])
    assert ask(store, asked, "known") == known
    assert ask(store, asked, "event_time")[0][0] == by_event_time[0][0] + 1


def test_edges_of_the_window_and_the_same_second():
    t = 100 * HOUR
    events = [Event("just outside", "ana", t - 5 * HOUR - 1, t - 1, 1),
              Event("on the edge", "ana", t - 5 * HOUR, t - 1, 2),
              Event("one second ago", "ana", t - 1, t - 1, 4), Event("same second", "ana", t, t, 8),
              Event("heard this second", "ana", t - 1, t, 16)]
    store = new_store(events)
    [values] = ask(store, [("ana", t)], "known")
    assert dict(zip(VIEW.names, values, strict=True))["sum_5h"] == 2 + 4


def test_last_breaks_ties_by_arrival():
    events = [Event("z", "ana", 50, 60, 1), Event("a", "ana", 50, 60, 2), Event("older", "ana", 40, 70, 3)]
    store = new_store(events)
    store.online.advance(100)
    [values] = ask(store, [("ana", 100)], "known")
    assert dict(zip(VIEW.names, values, strict=True))["last_24h"] == 2


def test_an_order_never_sees_its_own_result():
    """The order is placed at noon and delivered at 12:40. Only the same-day table counts that delivery."""
    placed = 12 * HOUR
    store = new_store([Event("its own delivery", "ana", placed + 2400, placed + 2400, 1500)])
    store.online.advance(DAY)
    counts = {kind: ask(store, [("ana", placed)], kind)[0][4] for kind in ("known", "event_time", "previous_day")}
    assert set(counts.values()) == {None}
    assert dict(zip(VIEW.names, ask(store, [("ana", placed)], "same_day")[0], strict=True))["last_24h"] == 1500


@settings(max_examples=60, deadline=None)
@given(event_logs(), questions, st.randoms(use_true_random=False))
def test_repeated_and_resent_events_change_nothing(events, asked, random):
    once = new_store(events)
    twice = new_store(events)
    again = random.sample(events, len(events))
    assert twice.ingest(VIEW.source, columns(again), 300 * HOUR) == 0
    twice.online.advance(300 * HOUR)
    once.online.advance(300 * HOUR)
    for kind in ("known", "event_time"):
        assert ask(once, asked, kind) == ask(twice, asked, kind)
    once.close()
    twice.close()

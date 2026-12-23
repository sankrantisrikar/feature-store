"""Runs, online reads and backfills, driven through random histories in time order."""
import tempfile

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from featurestore.definitions import HOUR
from featurestore.online import Refused
from tests.helpers import COURIERS, VIEW, event_logs, ingest, moments, new_store
from tests.oracle import Event, answer, served

STATUSES = {"fresh", "expired", "never"}


@st.composite
def schedules(draw):
    """(cutoff, published_at) pairs that never overlap, with jobs of different lengths and some long gaps."""
    cutoffs = sorted(draw(st.sets(moments, min_size=1, max_size=8)))
    runs, free_from = [], 0
    for cutoff in cutoffs:
        if cutoff >= free_from:
            published_at = cutoff + draw(st.sampled_from([0, 1, HOUR]))
            runs.append((cutoff, published_at))
            free_from = published_at + 1
    return runs


def replay(store, events, runs, reads, everything=False):
    """Do everything in the order of the clock. Within one second: reads, then events, then the job."""
    steps = [(t, 0, "read", (courier, t)) for courier, t in reads]
    steps += [(e.arrived_at, 1, "event", e) for e in events]
    steps += [(cutoff, 2, "compute", cutoff) for cutoff, _ in runs]
    steps += [(published_at, 3, "publish", published_at) for _, published_at in runs]
    prepared, seen, published = None, [], []
    for _, _, step, what in sorted(steps, key=lambda s: s[:2]):
        if step == "read":
            seen.append((*what, store.serve(f"r{len(seen)}", [VIEW], {"courier": what[0]}, what[1])[VIEW.key]))
        elif step == "event":
            ingest(store, [what])
        elif step == "compute":
            prepared = store.prepare(VIEW, what, everything)
        else:
            store.online.publish(prepared, what)
            published.append(prepared)
    return seen, published


def everyone(run, view=VIEW):
    return dict(zip(run.entities, run.values, strict=True))


@settings(max_examples=250, deadline=None)
@given(event_logs(), schedules(), st.lists(st.tuples(st.sampled_from(COURIERS), moments), max_size=15))
def test_served_values_match_the_promise(events, runs, reads):
    published = [(p, c) for c, p in runs]
    reads = reads + [(courier, p + 1) for p, _ in published for courier in COURIERS]  # each run, as soon as it is out
    store = new_store()
    seen, _ = replay(store, events, runs, reads)
    for courier, now, got in seen:
        assert got.status in STATUSES
        assert got.values == served(VIEW, events, published, courier, now)
    check = store.check_served(VIEW)
    assert check.compared == len(reads) and not check.different
    store.close()


@settings(max_examples=120, deadline=None)
@given(event_logs(), schedules(), st.integers(1, 4), st.randoms(use_true_random=False))
def test_a_backfill_equals_live_runs_whenever_it_is_done(events, runs, chunk, random):
    store = new_store()
    _, live = replay(store, events, runs, [])
    cutoffs = [c for c, _ in runs]
    late = 300 * HOUR
    ingest(store, [Event(f"late-{e.id}", e.entity, e.happened_at, late, e.value) for e in events[:3]])
    asked = [(courier, cutoff) for courier in COURIERS for cutoff in cutoffs]
    expected = [answer(VIEW, events, courier, cutoff, cutoff) for courier, cutoff in asked]
    names, times = [c for c, _ in asked], [t for _, t in asked]
    with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as other:
        rows = store.offline.backfill(VIEW, cutoffs, one, chunk=1)
        assert rows == sum(len(run.entities) for run in live)  # the same sparse rows as the live runs
        shuffled = random.sample(cutoffs, len(cutoffs))
        for _ in range(2):  # running it again changes nothing
            assert store.offline.backfill(VIEW, shuffled, other, chunk=chunk) == rows
        for folder in (one, other):
            if rows:
                assert store.offline.read_backfill(VIEW, folder, names, times) == expected
    store.close()


@settings(max_examples=80, deadline=None)
@given(event_logs(), schedules())
def test_recomputing_only_what_changed_equals_recomputing_everything(events, runs):
    some, all_of_them = new_store(), new_store()
    replay(some, events, runs, [])
    replay(all_of_them, events, runs, [], everything=True)
    now = runs[-1][1] + 1
    assert some.online.read(VIEW, COURIERS, now) == all_of_them.online.read(VIEW, COURIERS, now)
    some.close()
    all_of_them.close()


def one_delivery():
    return new_store([Event("e1", "ana", 10 * HOUR, 10 * HOUR, 60)])


def test_a_stopped_job_is_reported_and_never_looks_fresh():
    store = one_delivery()
    assert store.online.read(VIEW, ["ana"], 11 * HOUR)[0].status == "never"
    store.materialize(VIEW, 11 * HOUR)
    last_good = 11 * HOUR + VIEW.ttl
    assert store.online.read(VIEW, ["ana"], last_good)[0].status == "fresh"
    expired = store.online.read(VIEW, ["ana"], last_good + 1)[0]
    assert expired.status == "expired" and set(expired.values) == {None}


def test_reads_in_the_second_of_a_publish_agree():
    store = one_delivery()
    store.materialize(VIEW, 11 * HOUR)
    ingest(store, [Event("e2", "ana", 11 * HOUR, 11 * HOUR + 5, 90)])
    before = store.online.read(VIEW, ["ana"], 12 * HOUR)
    store.materialize(VIEW, 12 * HOUR)
    assert store.online.read(VIEW, ["ana"], 12 * HOUR) == before
    assert store.online.read(VIEW, ["ana"], 12 * HOUR + 1)[0].values[0] == 2


def test_the_online_store_refuses_questions_about_the_past():
    store = one_delivery()
    for hour in (11, 12, 13):
        store.materialize(VIEW, hour * HOUR)
    with pytest.raises(Refused, match="last two runs"):
        store.online.read(VIEW, ["ana"], 12 * HOUR)


def test_a_crash_while_publishing_leaves_the_old_run(tmp_path):
    store = new_store([Event("e1", "ana", 10 * HOUR, 10 * HOUR, 60), Event("e2", "bo", 10 * HOUR, 10 * HOUR, 60)],
                      folder=tmp_path)
    store.materialize(VIEW, 11 * HOUR)
    before = store.online.read(VIEW, COURIERS, 13 * HOUR)
    ingest(store, [Event("e3", "ana", 11 * HOUR, 11 * HOUR + 1, 90), Event("e4", "bo", 11 * HOUR, 11 * HOUR + 1, 90)])
    store.online.db.execute("""CREATE TRIGGER fail BEFORE INSERT ON online WHEN NEW.entity = 'bo'
                               BEGIN SELECT RAISE(ABORT, 'disk full'); END""")
    with pytest.raises(Exception, match="disk full"):
        store.materialize(VIEW, 12 * HOUR)
    store.close()

    reopened = new_store(folder=tmp_path)
    assert reopened.online.read(VIEW, COURIERS, 13 * HOUR) == before
    reopened.online.db.execute("DROP TRIGGER fail")
    reopened.materialize(VIEW, 12 * HOUR + 1)
    assert reopened.online.read(VIEW, COURIERS, 12 * HOUR + 1) == before  # the previous run is still whole
    assert reopened.online.read(VIEW, ["ana", "bo"], 13 * HOUR)[1].values[0] == 2


def test_two_jobs_at_once_cannot_overwrite_each_other():
    store = one_delivery()
    slow, quick = store.prepare(VIEW, 11 * HOUR), store.prepare(VIEW, 11 * HOUR + 1)
    store.online.publish(quick, 11 * HOUR + 2)
    with pytest.raises(Refused, match="Compute it again"):
        store.online.publish(slow, 11 * HOUR + 3)


def test_a_value_changed_by_hand_is_found():
    store = one_delivery()
    store.materialize(VIEW, 11 * HOUR)
    store.serve("good", [VIEW], {"courier": "ana"}, 12 * HOUR)
    store.online.db.execute("""UPDATE online SET "values" = replace("values", '60', '61')""")
    store.serve("bad", [VIEW], {"courier": "ana"}, 12 * HOUR)
    check = store.check_served(VIEW)
    assert check.compared == 2 and [d["request"] for d in check.different] == ["bad"]


def test_a_backfill_refuses_to_mix_with_another(tmp_path):
    store = one_delivery()
    store.offline.backfill(VIEW, [11 * HOUR, 12 * HOUR], tmp_path)
    with pytest.raises(ValueError, match="different backfill"):
        store.offline.backfill(VIEW, [13 * HOUR], tmp_path)

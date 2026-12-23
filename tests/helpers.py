from hypothesis import strategies as st

from featurestore import Feature, FeatureStore, Source, View
from featurestore.definitions import HOUR
from tests.oracle import Event

SOURCE = Source("deliveries", ("courier",), ("seconds_late",))
VIEW = View("courier", 1, SOURCE, "courier", (
    Feature("count_5h", "count", 5 * HOUR),
    Feature("sum_5h", "sum", 5 * HOUR, "seconds_late"),
    Feature("mean_24h", "mean", 24 * HOUR, "seconds_late"),
    Feature("min_24h", "min", 24 * HOUR, "seconds_late"),
    Feature("max_1h", "max", HOUR, "seconds_late"),
    Feature("last_24h", "last", 24 * HOUR, "seconds_late"),
), ttl=6 * HOUR)
COURIERS = ["ana", "bo", "nobody"]

# Whole hours make ties, exact window edges and midnights common. One second either side finds off-by-one mistakes.
moments = st.builds(lambda hour, nudge: max(hour * HOUR + nudge, 0),
                    st.integers(0, 60), st.sampled_from([0, 0, 0, -1, 1]))
# 2 and 7 hours differ from every window; otherwise an event leaving one window hides a missed arrival.
delays = st.sampled_from([0, 0, 1, HOUR, 2 * HOUR, 5 * HOUR, 7 * HOUR, 24 * HOUR, 30 * HOUR, -HOUR])  # -1: clock ahead


@st.composite
def event_logs(draw, largest=14):
    one = st.tuples(st.sampled_from(COURIERS[:2]), moments, delays, st.integers(-5, 5))
    drafts = draw(st.lists(one, max_size=largest))
    arrivals = sorted((max(happened + delay, 0), i) for i, (_, happened, delay, _) in enumerate(drafts))
    return [Event(f"e{i}", drafts[i][0], drafts[i][1], arrived, drafts[i][3]) for arrived, i in arrivals]


def columns(events):
    return {"event_id": [e.id for e in events], "happened_at": [e.happened_at for e in events],
            "courier": [e.entity for e in events], "seconds_late": [e.value for e in events]}


def ingest(store, events):
    return store.ingest(SOURCE, columns(events), [e.arrived_at for e in events])


def new_store(events=(), view=VIEW, folder=None):
    store = FeatureStore(folder)
    store.register(view)
    ingest(store, list(events))
    return store

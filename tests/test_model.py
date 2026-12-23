import numpy as np
import pytest

from bench.common import sign_flip_p
from featurestore.model import as_matrix, auc, fit, log_loss
from featurestore.world import make_world


def test_auc_counts_pairs_and_halves_ties():
    y, score = np.array([0, 1, 0, 1]), np.array([0.1, 0.4, 0.4, 0.9])
    assert auc(y, score) == pytest.approx((1 + 0.5 + 1 + 1) / 4)


def test_the_fit_is_a_minimum():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(500, 2))
    x[::7, 1] = np.nan
    y = (x[:, 0] + rng.normal(size=500) > 0).astype(int)
    model = fit(x, y)

    def objective(weights):
        p = 1 / (1 + np.exp(-model.inputs(x) @ weights))
        return log_loss(y, p) * len(y) + (weights[:-1] ** 2).sum() / 2

    for i in range(len(model.weights)):
        for step in (-0.01, 0.01):
            moved = model.weights.copy()
            moved[i] += step
            assert objective(moved) > objective(model.weights)


def test_missing_values_become_gaps():
    assert np.isnan(as_matrix([(1, None)])[0, 1])


def test_exact_paired_test():
    assert sign_flip_p([1.0, 1.0, 1.0]) == pytest.approx(2 / 8)


def test_the_world_is_repeatable_and_has_late_events():
    one, two = make_world(3, 5), make_world(3, 5)
    assert (one.arrived_at == two.arrived_at).all() and (one.courier == two.courier).all()
    assert 0.1 < (one.arrived_at - one.happened_at > 60).mean() < 0.2
    assert (one.happened_at > one.placed_at).all()

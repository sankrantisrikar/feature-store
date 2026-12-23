"""A plain logistic regression, so the experiment depends on the join and not on the model."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np


def as_matrix(rows: Sequence[tuple]) -> np.ndarray:
    return np.array([[np.nan if v is None else v for v in row] for row in rows], dtype=float)


@dataclass(frozen=True)
class Model:
    center: np.ndarray
    scale: np.ndarray
    weights: np.ndarray

    def inputs(self, x: np.ndarray) -> np.ndarray:
        """Standardized values with gaps set to the average, a flag per feature for gaps, and a constant."""
        gaps = np.isnan(x)
        return np.hstack([np.where(gaps, 0, (x - self.center) / self.scale), gaps, np.ones((len(x), 1))])

    def predict(self, x: np.ndarray) -> np.ndarray:
        return 1 / (1 + np.exp(-np.clip(self.inputs(x) @ self.weights, -30, 30)))


def fit(x: np.ndarray, y: np.ndarray, penalty: float = 1.0) -> Model:
    """Newton's method on the penalized log loss."""
    scale = np.nanstd(x, axis=0)
    model = Model(np.nanmean(x, axis=0), np.where(scale > 0, scale, 1), np.zeros(2 * x.shape[1] + 1))
    inputs = model.inputs(x)
    ridge = np.full(inputs.shape[1], penalty)
    ridge[-1] = 1e-9  # the constant is not penalized
    for _ in range(50):
        p = model.predict(x)
        gradient = inputs.T @ (p - y) + ridge * model.weights
        curvature = (inputs * (p * (1 - p))[:, None]).T @ inputs + np.diag(ridge)
        step = np.linalg.solve(curvature, gradient)
        model = Model(model.center, model.scale, model.weights - step)
        if np.abs(step).max() < 1e-8:
            break
    return model


def auc(y: np.ndarray, score: np.ndarray) -> float:
    """The chance that a late order scores above an order that was on time. Ties count half."""
    _, group, sizes = np.unique(score, return_inverse=True, return_counts=True)
    last = np.cumsum(sizes)
    rank = (last - (sizes - 1) / 2)[group]
    late = int(y.sum())
    return float((rank[y == 1].sum() - late * (late + 1) / 2) / (late * (len(y) - late)))


def log_loss(y: np.ndarray, p: np.ndarray) -> float:
    p = np.clip(p, 1e-12, 1 - 1e-12)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())

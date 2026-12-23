"""Shared by the benchmarks: where it ran, and how results are saved."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import numpy as np

from featurestore import FeatureStore
from featurestore.world import DELIVERIES, VIEWS, World

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"


def shell(*command: str) -> str:
    try:
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        return ""


class Recorder:
    """Notes the machine, the commit and the load before the work starts, and writes the result file at the end."""

    def __init__(self, name: str) -> None:
        self.name, self.started, self.load = name, time.time(), os.getloadavg()[0]

    def save(self, body: dict) -> None:
        changed = shell("git", "status", "--porcelain", "--", "featurestore", "bench", "tests")
        about = {
            "date": datetime.now(UTC).isoformat(timespec="seconds"),
            "commit": shell("git", "rev-parse", "--short", "HEAD") + (" plus uncommitted changes" if changed else ""),
            "machine": f"{shell('sysctl', '-n', 'machdep.cpu.brand_string') or platform.processor()}, "
                       f"{os.cpu_count()} cores, {platform.system()} {platform.release()}",
            "python": platform.python_version(), "duckdb": version("duckdb"), "numpy": version("numpy"),
            "seconds": round(time.time() - self.started),
            "load_average_before_and_after": [round(self.load, 1), round(os.getloadavg()[0], 1)],
        }
        RESULTS.mkdir(exist_ok=True)
        path = RESULTS / f"{self.name}.json"
        path.write_text(json.dumps({"about": about, **body}, indent=1) + "\n")
        print(f"wrote {path.relative_to(ROOT)}")


def loaded_store(world: World, folder: str | None = None) -> FeatureStore:
    """A store that has received every delivery of the world."""
    store = FeatureStore(folder)
    for view in VIEWS:
        store.register(view)
    order = np.argsort(world.arrived_at, kind="stable")
    store.ingest(DELIVERIES, world.events(order), world.arrived_at[order])
    return store


def add_schedule(store: FeatureStore, start: int, end: int, every: int) -> None:
    """Record runs without computing their rows. Enough for offline 'served' answers, which only need the times."""
    for view in VIEWS:
        store.online.db.executemany("INSERT INTO runs VALUES (?, ?, ?)",
                                    [(view.key, cutoff, cutoff) for cutoff in range(start, end, every)])


def interval(values: list[float], seed: int = 0) -> list[float]:
    """Mean and 95% bootstrap interval over worlds."""
    values = np.array(values)
    means = np.random.default_rng(seed).choice(values, (10_000, len(values))).mean(axis=1)
    return [round(float(v), 4) for v in (values.mean(), *np.quantile(means, [0.025, 0.975]))]


def sign_flip_p(differences: list[float]) -> float:
    """Exact paired test: how often random signs give a mean this far from zero."""
    d = np.array(differences)
    signs = ((np.arange(2 ** len(d))[:, None] >> np.arange(len(d))) & 1).astype(np.int8) * 2 - 1
    return float((np.abs(signs @ d) >= abs(d.sum()) - 1e-12).mean())

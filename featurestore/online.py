"""What the model reads at request time, and the record of when it was published. SQLite.

A read is a function of its time: it returns the last run published strictly before `now`. The current and the previous
row of each entity are kept, so that reads in the same second as a publish still get one definite answer.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .definitions import View

SCHEMA = """
CREATE TABLE IF NOT EXISTS definitions (key TEXT PRIMARY KEY, body TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS clock (id INTEGER PRIMARY KEY CHECK (id = 1), now INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    view TEXT, published_at INTEGER, cutoff INTEGER NOT NULL, PRIMARY KEY (view, published_at)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS online (
    view TEXT, entity TEXT, cutoff INTEGER, "values" TEXT NOT NULL, PRIMARY KEY (view, entity, cutoff)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS served (
    id INTEGER PRIMARY KEY, request TEXT NOT NULL, view TEXT NOT NULL, entity TEXT NOT NULL, asked_at INTEGER NOT NULL,
    status TEXT NOT NULL, "values" TEXT NOT NULL);
INSERT OR IGNORE INTO clock VALUES (1, 0);
"""


class Refused(ValueError):
    """The request would break a guarantee. The message says which."""


@dataclass(frozen=True)
class Run:
    view: View
    cutoff: int
    after: int | None  # cutoff of the run this one builds on
    entities: list[str]
    values: list[tuple]


@dataclass(frozen=True)
class Answer:
    values: tuple
    status: str  # fresh, expired, or never when nothing was published yet
    cutoff: int | None


def answer_for(view: View, cutoff: int | None, now: int, values: tuple | None) -> Answer:
    """Apply the time to live. Shared by online reads and the offline 'served' answer."""
    nothing = (None,) * len(view.features)
    if cutoff is None:
        return Answer(nothing, "never", None)
    if now - cutoff > view.ttl:
        return Answer(nothing, "expired", cutoff)
    return Answer(view.empty if values is None else values, "fresh", cutoff)


class OnlineStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self, kind: str = "IMMEDIATE"):
        self.db.execute(f"BEGIN {kind}")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- the store's clock ---

    def now(self) -> int:
        return self.db.execute("SELECT now FROM clock").fetchone()[0]

    def advance(self, now: int) -> None:
        if now < self.now():
            raise Refused(f"The store's clock is at {self.now()} and cannot go back to {now}. "
                          "Accepting this would change answers already given.")
        self.db.execute("UPDATE clock SET now = ?", (now,))

    # --- definitions ---

    def define(self, key: str, body: str) -> None:
        """Remember a definition, or refuse a different one under the same name."""
        self.db.execute("INSERT OR IGNORE INTO definitions VALUES (?, ?)", (key, body))
        if self.db.execute("SELECT body FROM definitions WHERE key = ?", (key,)).fetchone()[0] != body:
            raise Refused(f"'{key}' is already defined differently. Values computed under the old definition would be "
                          "mixed with new ones. Register a new version instead.")

    # --- runs ---

    def runs(self, view: View) -> list[tuple[int, int]]:
        """(published_at, cutoff) of every run, oldest first."""
        return self.db.execute("SELECT published_at, cutoff FROM runs WHERE view = ? ORDER BY published_at",
                               (view.key,)).fetchall()

    def last_run(self, view: View) -> tuple[int, int] | None:
        return self.db.execute(
            "SELECT published_at, cutoff FROM runs WHERE view = ? ORDER BY published_at DESC LIMIT 1",
            (view.key,)).fetchone()

    def publish(self, run: Run, published_at: int) -> None:
        """Make a whole run visible at once."""
        key = run.view.key
        with self.transaction():
            last = self.last_run(run.view)
            if (last and last[1]) != run.after:
                raise Refused("Another run was published while this one was being computed. Compute it again.")
            if last and published_at <= last[0]:
                raise Refused("Two runs of one view cannot be published in the same second.")
            self.advance(published_at)
            self.db.executemany(  # keep only the newest row that is already there
                """DELETE FROM online WHERE view = ?1 AND entity = ?2
                   AND cutoff < (SELECT max(cutoff) FROM online WHERE view = ?1 AND entity = ?2)""",
                [(key, entity) for entity in run.entities])
            self.db.executemany("INSERT INTO online VALUES (?, ?, ?, ?)", [
                (key, entity, run.cutoff, json.dumps(values))
                for entity, values in zip(run.entities, run.values, strict=True)])
            self.db.execute("INSERT INTO runs VALUES (?, ?, ?)", (key, published_at, run.cutoff))

    # --- reads ---

    def read(self, view: View, entities: Sequence[str], now: int) -> list[Answer]:
        with self.transaction("DEFERRED"):  # one snapshot for all the statements below
            latest = self.db.execute(
                "SELECT published_at, cutoff FROM runs WHERE view = ? ORDER BY published_at DESC LIMIT 3",
                (view.key,)).fetchall()
            visible = next((cutoff for published_at, cutoff in latest[:2] if published_at < now), None)
            if visible is None and len(latest) == 3:
                raise Refused("The online store only holds the last two runs. Ask the offline store about the past.")
            answers = []
            for entity in entities:
                row = self.db.execute(
                    """SELECT "values" FROM online WHERE view = ? AND entity = ? AND cutoff <= ?
                       ORDER BY cutoff DESC LIMIT 1""", (view.key, entity, visible)).fetchone()
                answers.append(answer_for(view, visible, now, tuple(json.loads(row[0])) if row else None))
            return answers

    def log(self, request: str, view: View, entity: str, now: int, answer: Answer) -> None:
        """Record what was served. Also moves the clock, so nothing can later be published before this read."""
        self.db.execute("UPDATE clock SET now = max(now, ?)", (now,))
        self.db.execute("INSERT INTO served VALUES (NULL, ?, ?, ?, ?, ?, ?)",
                        (request, view.key, entity, now, answer.status, json.dumps(answer.values)))

    def logged(self, view: View) -> list[tuple[str, str, int, str, tuple]]:
        rows = self.db.execute(
            'SELECT request, entity, asked_at, status, "values" FROM served WHERE view = ? ORDER BY id', (view.key,))
        return [(*row[:4], tuple(json.loads(row[4]))) for row in rows]

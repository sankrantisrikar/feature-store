"""The event log, and the one query that turns it into feature values. DuckDB.

Every question has two clocks: `window_end` and `known_by`, the arrival limit. An event counts when
    window_end - window <= happened_at < window_end    and    arrived_at < known_by
Training, serving and backfill all go through `answer_sql`, so they cannot disagree with each other.
"""
from __future__ import annotations

import os
from collections.abc import Sequence
from itertools import batched, pairwise
from pathlib import Path

import duckdb
import numpy as np

from .definitions import Feature, Source, View

NO_LIMIT = 2**62


def feature_sql(feature: Feature) -> str:
    inside = f"FILTER (WHERE e.happened_at >= q.window_end - {feature.window})"
    value = f'e."{feature.column}"'
    if feature.aggregate == "count":
        return f"count(*) {inside}"
    if feature.aggregate == "sum":
        return f"(sum({value}) {inside})::BIGINT"
    if feature.aggregate == "mean":
        return f"(sum({value}) {inside})::BIGINT / (count(*) {inside})"
    if feature.aggregate == "last":  # the latest to happen; among ties, the latest to arrive
        return f"max_by({value}, (e.happened_at, e.seq)) {inside}"
    return f"{feature.aggregate}({value}) {inside}"


def answer_sql(view: View, questions: str) -> str:
    """Feature values for every row of `questions(question, entity, window_end, known_by)`.

    A window overlaps at most two blocks of time that are as long as itself. Joining on the block means a question meets
    only events near its window, however long the entity's history is.
    """
    block = view.longest_window
    columns = ", ".join(f'{feature_sql(f)} AS "{f.name}"' for f in view.features)
    filled = ", ".join(f'coalesce(a."{f.name}", {f.empty}) AS "{f.name}"' if f.empty is not None else f'a."{f.name}"'
                       for f in view.features)
    return f"""
        WITH probes AS (
            SELECT *, window_end // {block} AS block FROM {questions}
            UNION ALL
            SELECT *, window_end // {block} - 1 AS block FROM {questions}
        ), answers AS (
            SELECT q.question, {columns}
            FROM probes q JOIN "{view.source.name}" e
              ON e."{view.entity}" = q.entity AND e.happened_at // {block} = q.block
             AND e.happened_at >= q.window_end - {block} AND e.happened_at < q.window_end
             AND e.arrived_at < q.known_by
            GROUP BY q.question
        )
        SELECT q.question, q.entity, q.window_end, {filled}
        FROM {questions} q LEFT JOIN answers a USING (question)"""


class OfflineStore:
    def __init__(self, path: str | Path = ":memory:", threads: int = 3) -> None:
        self.db = duckdb.connect(str(path), config={"threads": threads})

    def close(self) -> None:
        self.db.close()

    def run(self, sql: str, parameters: dict | None = None, **tables: dict[str, np.ndarray]) -> list[tuple]:
        """Run one statement. `tables` are columns of arrays that the statement can read by name."""
        for name, columns in tables.items():
            self.db.register(name, columns)
        try:
            return self.db.execute(sql, parameters or {}).fetchall()
        finally:
            for name in tables:
                self.db.unregister(name)

    def add_source(self, source: Source) -> None:
        columns = [f'"{name}" VARCHAR NOT NULL' for name in source.entities]
        columns += [f'"{name}" BIGINT NOT NULL' for name in source.values]
        self.run(f'CREATE TABLE IF NOT EXISTS "{source.name}" (seq BIGINT NOT NULL, event_id VARCHAR PRIMARY KEY, '
                 f"happened_at BIGINT NOT NULL, arrived_at BIGINT NOT NULL, {', '.join(columns)})")

    def append(self, source: Source, events: dict[str, np.ndarray]) -> int:
        """Add events in the order given. An event id seen before is ignored, so a phone may safely send twice."""
        names = ", ".join(f'"{name}"' for name in ("event_id", "happened_at", "arrived_at", *source.entities,
                                                   *source.values))
        batch = {**events, "position": np.arange(len(events["event_id"]))}
        [(added,)] = self.run(f"""
            INSERT OR IGNORE INTO "{source.name}" (seq, {names})
            SELECT (SELECT coalesce(max(seq) + 1, 0) FROM "{source.name}") + position, {names} FROM batch
            QUALIFY row_number() OVER (PARTITION BY event_id ORDER BY position) = 1
            ORDER BY position""", batch=batch)
        return added

    def values_at(self, view: View, entities: Sequence[str], at: Sequence[int], known_by: Sequence[int]) -> list[tuple]:
        """One tuple of feature values per question, in the order asked."""
        if not len(entities):
            return []
        questions = {"question": np.arange(len(entities)), "entity": np.array(entities, dtype=object),
                     "window_end": np.array(at, dtype=np.int64), "known_by": np.array(known_by, dtype=np.int64)}
        rows = self.run(answer_sql(view, "questions") + " ORDER BY question", questions=questions)
        return [row[3:] for row in rows]

    def changed_sql(self, view: View) -> str:
        """Entities whose values may differ at a cutoff from the cutoff before it.

        An event starts to count when it has both happened and arrived, and stops when it leaves a window. Nothing else
        can change a value. One that arrives after its window has passed never counts, so it never stops counting.
        """
        starts = "greatest(happened_at, arrived_at)"
        moments = [f'SELECT "{view.entity}" AS entity, {starts} AS moment FROM "{view.source.name}"']
        moments += [f'SELECT "{view.entity}", happened_at + {window} FROM "{view.source.name}" '
                    f"WHERE {starts} < happened_at + {window}"
                    for window in sorted({f.window for f in view.features})]
        return f"""
            SELECT DISTINCT m.entity, c.cutoff
            FROM ({" UNION ALL ".join(moments)}) m ASOF JOIN cutoffs c ON m.moment < c.cutoff
            WHERE m.moment >= $since"""

    def changed(self, view: View, cutoff: int, since: int | None) -> list[str]:
        rows = self.run(f"SELECT entity FROM ({self.changed_sql(view)}) ORDER BY entity",
                        {"since": -1 if since is None else since}, cutoffs={"cutoff": np.array([cutoff])})
        return [entity for (entity,) in rows]

    def entities(self, view: View, known_by: int) -> list[str]:
        rows = self.run(f'SELECT DISTINCT "{view.entity}" AS entity FROM "{view.source.name}" '
                        "WHERE arrived_at < $known_by ORDER BY entity", {"known_by": known_by})
        return [entity for (entity,) in rows]

    def backfill(self, view: View, cutoffs: Sequence[int], folder: str | Path, chunk: int = 200) -> int:
        """Write what runs at these cutoffs would have held, as Parquet. Only changed rows are stored.

        Each chunk is written to a temporary name and then moved, so an interrupted backfill can simply run again.
        """
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        cutoffs = sorted(set(cutoffs))
        parts = list(batched(cutoffs, chunk))
        starts = [-1] + [before[-1] for before, _ in pairwise(parts)]
        targets = [folder / f"{view.name}-v{view.version}-{view.fingerprint}-{part[0]:012d}.parquet" for part in parts]
        if set(folder.glob("*.parquet")) - set(targets):
            raise ValueError(f"{folder} holds files from a different backfill. Use an empty folder.")
        written = 0
        for part, since, target in zip(parts, starts, targets, strict=True):
            self.run(f"""
                CREATE OR REPLACE TEMP TABLE backfill_questions AS
                SELECT row_number() OVER () AS question, entity, cutoff AS window_end, cutoff AS known_by
                FROM ({self.changed_sql(view)})""", {"since": since}, cutoffs={"cutoff": np.array(part)})
            temporary = target.with_suffix(".tmp")
            [(rows,)] = self.run(f"""
                COPY (SELECT * EXCLUDE (question, window_end), window_end AS cutoff
                      FROM ({answer_sql(view, "backfill_questions")}) ORDER BY cutoff, entity)
                TO '{str(temporary).replace("'", "''")}' (FORMAT parquet)""")
            os.replace(temporary, target)
            written += rows
        return written

    def read_backfill(self, view: View, folder: str | Path, entities: Sequence[str], cutoffs: Sequence[int]
                      ) -> list[tuple]:
        """Values from a backfill: the last stored row of each entity at or before the cutoff."""
        names = ", ".join(f'h."{name}"' for name in view.names)
        wanted = {"question": np.arange(len(entities)), "entity": np.array(entities, dtype=object),
                  "cutoff": np.array(cutoffs, dtype=np.int64)}
        rows = self.run(f"""
            SELECT h.entity IS NOT NULL, {names}
            FROM wanted w ASOF LEFT JOIN read_parquet($files) h ON w.entity = h.entity AND w.cutoff >= h.cutoff
            ORDER BY w.question""", {"files": str(Path(folder) / "*.parquet")}, wanted=wanted)
        return [row[1:] if row[0] else view.empty for row in rows]

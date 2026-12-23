"""What a feature is: a source of events, and windowed aggregates over it."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass

MINUTE, HOUR, DAY = 60, 3600, 86400
AGGREGATES = ("count", "sum", "mean", "min", "max", "last")
NAME = re.compile(r"[a-z][a-z0-9_]*")
RESERVED = {"seq", "event_id", "happened_at", "arrived_at", "entity", "question",
            "window_end", "known_by", "cutoff"}


class DefinitionError(ValueError):
    pass


def check_name(name: str) -> None:
    """Names go into SQL, so only plain ones are allowed."""
    if not NAME.fullmatch(name) or name in RESERVED:
        raise DefinitionError(f"'{name}' is not a usable name: use lower-case letters, digits and underscores.")


@dataclass(frozen=True)
class Source:
    """A log of events. Values are integers, so that sums do not depend on the order of addition."""
    name: str
    entities: tuple[str, ...]
    values: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in (self.name, *self.entities, *self.values):
            check_name(name)
        if len(set(self.entities + self.values)) < len(self.entities + self.values):
            raise DefinitionError(f"Source '{self.name}' uses a column name twice.")


@dataclass(frozen=True)
class Feature:
    name: str
    aggregate: str
    window: int  # seconds
    column: str | None = None  # not needed for count

    def __post_init__(self) -> None:
        check_name(self.name)
        if self.aggregate not in AGGREGATES:
            raise DefinitionError(f"Unknown aggregate '{self.aggregate}'. Choose one of {', '.join(AGGREGATES)}.")
        if self.window <= 0:
            raise DefinitionError(f"Feature '{self.name}' needs a window longer than zero.")
        if (self.column is None) != (self.aggregate == "count"):
            raise DefinitionError(f"Feature '{self.name}': every aggregate except count needs a column.")

    @property
    def empty(self) -> int | None:
        """The value when no event is in the window."""
        return 0 if self.aggregate in ("count", "sum") else None


@dataclass(frozen=True)
class View:
    """Features of one kind of entity that are computed and served together."""
    name: str
    version: int
    source: Source
    entity: str
    features: tuple[Feature, ...]
    ttl: int  # seconds a published run may be used

    def __post_init__(self) -> None:
        check_name(self.name)
        if self.entity not in self.source.entities:
            raise DefinitionError(f"'{self.entity}' is not an entity of source '{self.source.name}'.")
        names = [f.name for f in self.features]
        if not names or len(set(names)) < len(names):
            raise DefinitionError(f"View '{self.name}' needs features with different names.")
        for feature in self.features:
            if feature.column is not None and feature.column not in self.source.values:
                raise DefinitionError(f"Source '{self.source.name}' has no value column '{feature.column}'.")
        if self.ttl <= 0:
            raise DefinitionError(f"View '{self.name}' needs a time to live longer than zero.")

    @property
    def key(self) -> str:
        return f"{self.name}:v{self.version}"

    @property
    def longest_window(self) -> int:
        return max(f.window for f in self.features)

    @property
    def names(self) -> list[str]:
        return [f.name for f in self.features]

    @property
    def empty(self) -> tuple:
        return tuple(f.empty for f in self.features)

    @property
    def fingerprint(self) -> str:
        """Changes whenever anything that affects a value changes."""
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]

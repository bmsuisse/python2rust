from dataclasses import dataclass, field


@dataclass
class Point:
    x: float
    y: float = 0.0
    label: str = "origin"
    history: list[float] = field(default_factory=list)


@dataclass(frozen=True)
class Size:
    width: int
    height: int

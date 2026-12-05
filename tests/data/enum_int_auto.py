from enum import Enum, IntEnum, StrEnum, auto


class Level(IntEnum):
    LOW = 1
    HIGH = 10


class Phase(Enum):
    START = auto()
    MIDDLE = auto()
    END = auto()


class Slug(StrEnum):
    ALPHA = auto()
    BETA = auto()

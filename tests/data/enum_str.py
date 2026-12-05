from enum import Enum, StrEnum


class Color(Enum):
    RED = "red"
    DARK_BLUE = "dark-blue"
    green = "green"


class Mode(StrEnum):
    READ = "r"
    WRITE = "w"

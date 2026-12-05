from typing import NamedTuple


class Coord(NamedTuple):
    lat: float
    lon: float
    name: str = "unknown"

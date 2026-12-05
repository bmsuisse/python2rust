from typing import Literal, NewType, Optional, Union

UserId = NewType("UserId", int)
Name = str
MaybeInt = Optional[int]
Number = Union[int, float]
Mode = Literal["fast", "slow"]
Names = list[str]

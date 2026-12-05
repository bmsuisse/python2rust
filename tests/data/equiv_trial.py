"""Regressions found by porting trials: outputs that compiled but were wrong."""


def cell(value: object) -> str:
    if value is None:
        return "NULL"
    return "other"


def present(value: object) -> bool:
    return value is not None


def eq_none(value: object) -> bool:
    return value == None  # noqa: E711


def optional_object(value: object | None) -> list[bool]:
    return [value is None, value is not None]

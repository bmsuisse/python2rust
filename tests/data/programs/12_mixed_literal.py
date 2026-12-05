import json


def mixed() -> str:
    return json.dumps({"a": 1, "b": [1, 2.5, None], "c": "x"})


def mixed2() -> str:
    xs = [1, 2.5]
    return json.dumps(xs)


def mixed3() -> str:
    xs = [1, "a", True]
    return str(len(xs)) + json.dumps(xs)


def main() -> None:
    print(mixed())
    print(mixed2())
    print(mixed3())


main()

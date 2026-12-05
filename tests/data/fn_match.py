def command(cmd: str) -> int:
    match cmd:
        case "start":
            return 1
        case "stop" | "halt":
            return 2
        case _:
            return 0


def code(n: int) -> str:
    match n:
        case 0:
            return "zero"
        case 1 | 2:
            return "small"
        case x if x < 0:
            return "negative"
        case other:
            return f"big {other}"


def flag(b: bool) -> int:
    match b:
        case True:
            return 1
        case False:
            return 0

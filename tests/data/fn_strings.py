def greet(name: str) -> str:
    return "Hello, " + name + "!"


def shout(name: str) -> str:
    return name.upper() + "?" * 3


def join_words(words: list[str]) -> str:
    return " ".join(words)


def split_csv(line: str) -> list[str]:
    return line.split(",")


def first_word(line: str) -> str:
    return line.split()[0]


def clean(text: str) -> str:
    return text.strip().lower().replace("  ", " ")


def tidy(text: str) -> str:
    return text.strip("-_ ").lstrip(">").rstrip("<")


def check(text: str, prefix: str) -> bool:
    return text.startswith(prefix) and not text.endswith("!") and "x" in text


def where(text: str) -> int:
    return text.find("ab") + text.count("a")


def unprefix(text: str) -> str:
    return text.removeprefix("v").removesuffix(".0")


def classify(text: str) -> bool:
    return text.isdigit() or text.isalpha() or text.isalnum() or text.isspace()

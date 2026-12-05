counter = 0


def bump() -> int:
    global counter
    counter += 1
    return counter


def main() -> None:
    bump()
    bump()
    print(counter)


if __name__ == "__main__":
    main()

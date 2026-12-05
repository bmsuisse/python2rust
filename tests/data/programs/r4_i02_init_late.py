def compute() -> int:
    return LATER + 1


EARLY = 1
print("early", EARLY)


def main() -> None:
    print("main", compute())


LATER = 41

if __name__ == "__main__":
    main()

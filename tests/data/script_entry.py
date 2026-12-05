def main() -> int:
    return 1


if __name__ == "__main__":
    main()

print("side effect")

for _n in range(2):
    print("loop", _n)

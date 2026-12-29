"""Start the local parcel ordering example."""

from routing.handlers import checkout


def main() -> None:
    receipt = checkout("MUG-01", 2, "buyer@example.test")
    print(receipt)


if __name__ == "__main__":
    main()

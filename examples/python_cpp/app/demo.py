from native_math import increment as native_increment


def main(value: int) -> int:
    return native_increment(value)


if __name__ == "__main__":
    print(main(41))

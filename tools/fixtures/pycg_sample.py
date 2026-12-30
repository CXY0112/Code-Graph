class Base:
    def close(self):
        return 0


class Child(Base):
    def close(self):
        return 1


def create():
    return Child()


def apply(fn):
    return fn()


def use_factory():
    return create().close()


def use_inheritance():
    return Child().close()


def use_callback():
    return apply(use_factory)

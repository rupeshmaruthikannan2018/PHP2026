import pytest

from second_memory import Memory

KEY = b"test-key-" + b"0" * 24


class Clock:
    def __init__(self):
        self.now = 1_750_000_000.0

    def __call__(self):
        self.now += 1
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def m(tmp_path, clock):
    with Memory(tmp_path / "m.db", key=KEY, clock=clock) as memory:
        yield memory

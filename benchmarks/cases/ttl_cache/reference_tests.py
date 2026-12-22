from ttl_cache import TTLCache


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_expires_late():
    clock = Clock()
    c = TTLCache(2, 10, clock)
    c.set("a", 1)
    clock.now = 10
    assert c.get("a") is None


def test_get_not_a_use():
    c = TTLCache(2, 10, Clock())
    c.set("a", 1)
    c.set("b", 2)
    c.get("a")
    c.set("c", 3)
    assert c.get("a") == 1


def test_update_evicts():
    c = TTLCache(2, 10, Clock())
    c.set("a", 1)
    c.set("b", 2)
    c.set("b", 3)
    assert c.get("a") == 1

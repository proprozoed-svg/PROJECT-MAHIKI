"""Small fakes: a journal that records events, and a settable clock."""


class FakeJournal:
    def __init__(self):
        self.events = []

    def append(self, who, event, **fields):
        self.events.append((event, fields))
        return {}

    def kinds(self, prefix=""):
        return [e for e, _ in self.events if e.startswith(prefix)]


class Clock:
    def __init__(self, t):
        self.t = float(t)

    def __call__(self):
        return self.t

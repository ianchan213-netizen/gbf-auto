"""Detect sustained page inactivity while ignoring visible countdowns."""
import random
import re
import time

_CLOCK = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_SECONDS = re.compile(r"\b\d+\s*(?:seconds?|secs?)\b|\d+\s*秒", re.I)
IDLE_MIN_SECONDS = 60
IDLE_MAX_SECONDS = 100


def fingerprint(state):
    text = _SECONDS.sub("<seconds>", _CLOCK.sub("<clock>", state.get("text") or ""))
    return (
        state.get("url"), state.get("epoch"), state.get("turn"),
        bool(state.get("full") or state.get("ready")),
        bool(state.get("active") or state.get("full_active")),
        bool(state.get("attack")), bool(state.get("dialog")),
        bool(state.get("done") or state.get("result")),
        state.get("cutin") or "", " ".join(text.split()),
    )


class IdleWatch:
    def __init__(self, now=time.monotonic, choose=random.uniform, observe=None):
        self.now = now
        self.choose = choose
        self.observe = observe
        self.since = None
        self.reset()

    def reset(self):
        was_tracking = self.since is not None
        self.last = None
        self.since = None
        self.limit = None
        if was_tracking and self.observe:
            self.observe(None)

    def due(self, state):
        key = fingerprint(state)
        now = self.now()
        if self.since is None or key != self.last:
            self.last = key
            self.since = now
            self.limit = self.choose(IDLE_MIN_SECONDS, IDLE_MAX_SECONDS)
            if self.observe:
                self.observe({"since": now, "limit": self.limit})
            return False
        if now - self.since < self.limit:
            return False
        # A new interval starts after the caller attempts the refresh.
        self.reset()
        return True

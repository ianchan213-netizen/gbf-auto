"""Per-battle refresh budget shared by the battle runners."""

import random
import time

ENTRY_CHANCE = 0.30
FULL_DELAY = (10.0, 15.0)


class BattleRefresh:
    def __init__(self, *, now=None):
        self.now = now or time.monotonic
        self.entry = random.random() < ENTRY_CHANCE
        self.deadline = None
        self.finished = False

    def entered(self):
        refresh, self.entry = self.entry, False
        return refresh

    def full_started(self, turn):
        if str(turn) == "1" and self.deadline is None and not self.finished:
            delay = random.uniform(*FULL_DELAY)
            self.deadline = self.now() + delay
            return delay

    @property
    def pending(self):
        return self.deadline is not None and not self.finished

    def due(self):
        if self.pending and self.now() >= self.deadline:
            self.finished = True
            return True
        return False

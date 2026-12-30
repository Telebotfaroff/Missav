"""Conservative resource limits for small Linux hosts and containers."""
from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import MutableMapping
from pathlib import Path
import os

log = logging.getLogger(__name__)
MIB = 1024 * 1024


def env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        log.warning("Invalid %s; using %s", name, default)
        value = default
    return max(minimum, min(maximum, value))


def available_memory_bytes() -> int | None:
    """Return the smaller of host and effective cgroup memory headroom."""
    available = []
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                available.append(int(line.split()[1]) * 1024)
                break
    except (OSError, ValueError, IndexError):
        pass
    root = Path("/sys/fs/cgroup")
    groups = {root, root / "memory"}
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            _, controllers, relative = line.split(":", 2)
            if not controllers or "memory" in controllers.split(","):
                base = root if not controllers else root / "memory"
                group = base / relative.lstrip("/")
                while group.is_relative_to(base):
                    groups.add(group)
                    if group == base:
                        break
                    group = group.parent
    except (OSError, ValueError):
        pass
    for group in groups:
        for limit_name, usage_name in (("memory.max", "memory.current"),
                                       ("memory.limit_in_bytes", "memory.usage_in_bytes")):
            try:
                limit = int((group / limit_name).read_text().strip())
                if not 0 < limit < 2**60:
                    continue
                usage = int((group / usage_name).read_text().strip())
                stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
                inactive = int(stats.get("total_inactive_file", stats.get("inactive_file", "0")))
                available.append(max(0, limit - max(0, usage - inactive)))
            except (OSError, ValueError):
                continue
    return min(available) if available else None


class MemoryBudget:
    def __init__(self) -> None:
        self.reserve = env_int("MISSAV_MIN_FREE_RAM_MIB", 384, 0, 3072) * MIB
        self.paused = False
        self.checked = -float("inf")

    def can_start(self) -> bool:
        if not self.reserve:
            return True
        now = time.monotonic()
        if now - self.checked >= 2:
            self.checked = now
            available = available_memory_bytes()
            paused = available is not None and available < self.reserve
            if paused != self.paused:
                log.warning("RAM headroom low; pausing new jobs" if paused else "RAM headroom restored; resuming jobs")
            self.paused = paused
        return not self.paused


class BoundedCache(MutableMapping):
    """LRU cache for transient inline-keyboard state, never persistent jobs."""
    def __init__(self, capacity: int, ttl: float = 7200) -> None:
        self.capacity = capacity
        self.ttl = ttl
        self._items = OrderedDict()

    def __getitem__(self, key):
        value, expires = self._items[key]
        if expires <= time.monotonic():
            del self._items[key]
            raise KeyError(key)
        self._items.move_to_end(key)
        return value

    def __setitem__(self, key, value):
        self._items[key] = (value, time.monotonic() + self.ttl)
        self._items.move_to_end(key)
        while len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def __delitem__(self, key):
        del self._items[key]

    def _expire(self):
        now = time.monotonic()
        for key, (_, expires) in list(self._items.items()):
            if expires <= now:
                del self._items[key]

    def __iter__(self):
        self._expire()
        return iter(self._items)

    def __len__(self):
        self._expire()
        return len(self._items)

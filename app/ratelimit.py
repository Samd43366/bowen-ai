"""Small in-memory sliding-window limiter for chat, keyed by user id or client address.
Per process: adequate for one instance; move to Redis before running several."""

import re
import time
from collections import defaultdict, deque

_UNITS = {"second": 1, "minute": 60, "hour": 3600}
_hits: dict[str, deque] = defaultdict(deque)


def parse(spec: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(second|minute|hour)\s*", spec)
    if not m:
        raise ValueError(f"bad rate limit {spec!r}")
    return int(m.group(1)), _UNITS[m.group(2)]


def allow(key: str, spec: str) -> bool:
    limit, window = parse(spec)
    now = time.monotonic()
    q = _hits[key]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    if len(_hits) > 20_000:  # bound memory
        for k in [k for k, v in _hits.items() if not v or now - v[-1] > 3600]:
            _hits.pop(k, None)
    return True


def reset() -> None:
    _hits.clear()

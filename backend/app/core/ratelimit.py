"""Fixed-window rate limiter backed by Redis, with an in-process fallback when Redis is unavailable."""
import logging
import threading
import time

from app.core.config import get_settings

log = logging.getLogger(__name__)


class RateLimiter:
    def __init__(self) -> None:
        self._redis = None
        self._redis_checked = 0.0
        self._mem: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def _client(self):
        if self._redis is None and time.time() - self._redis_checked > 30:
            self._redis_checked = time.time()
            try:
                import redis
                c = redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=0.3, socket_timeout=0.3)
                c.ping()
                self._redis = c
            except Exception:  # noqa: BLE001
                log.warning("rate limiter: Redis unavailable, using in-process limiter")
                self._redis = None
        return self._redis

    def hit(self, key: str, limit: int, window_seconds: int = 60) -> bool:
        """Record a hit; return True if allowed."""
        bucket = int(time.time() // window_seconds)
        full = f"sv:rl:{key}:{bucket}"
        client = self._client()
        if client is not None:
            try:
                n = client.incr(full)
                if n == 1:
                    client.expire(full, window_seconds + 1)
                return n <= limit
            except Exception:  # noqa: BLE001
                self._redis = None
        with self._lock:
            b, n = self._mem.get(full, (bucket, 0))
            n += 1
            self._mem[full] = (bucket, n)
            if len(self._mem) > 10000:
                self._mem = {k: v for k, v in self._mem.items() if v[0] == bucket}
            return n <= limit

    def reset(self) -> None:
        with self._lock:
            self._mem.clear()


limiter = RateLimiter()

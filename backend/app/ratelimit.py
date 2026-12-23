"""A simple fixed-window rate limit in Redis."""

from __future__ import annotations

import time

from redis.asyncio import Redis


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def hit(self, bucket: str, limit: int, window_seconds: int = 60) -> bool:
        """Count one attempt; return True if the caller is over the limit."""
        key = f"codelens:ratelimit:{bucket}:{int(time.time() // window_seconds)}"
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds + 1)
            count, _ = await pipe.execute()
        return int(count) > limit

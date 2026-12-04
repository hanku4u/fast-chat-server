from __future__ import annotations

from fast_chat_server.bus.base import Bus
from fast_chat_server.bus.memory import MemoryCache, MemoryNotifier


def create_bus(redis_url: str | None, *, namespace: str) -> Bus:
    """Build the bus. ``namespace`` (normally the server name) prefixes every Redis key,
    so several homeservers can share one Redis/Dragonfly instance."""
    if not redis_url:
        return Bus(notifier=MemoryNotifier(), cache=MemoryCache(), backend="memory")

    try:
        from redis.asyncio import Redis
    except ImportError as exc:  # pragma: no cover - depends on installed extras
        raise RuntimeError(
            "redis_url is set but the redis package is missing: "
            "pip install 'fast-chat-server[redis]'"
        ) from exc

    from fast_chat_server.bus.redis import RedisCache, RedisNotifier

    client = Redis.from_url(redis_url)
    prefix = f"fcs:{namespace}:"
    return Bus(
        notifier=RedisNotifier(client, prefix),
        cache=RedisCache(client, prefix),
        backend="redis",
        _closers=(client,),
    )

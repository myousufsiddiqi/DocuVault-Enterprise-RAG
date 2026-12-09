import threading
from typing import Optional
import redis

from app.core.config import settings

_lock = threading.Lock()
_binary_pool: Optional[redis.ConnectionPool] = None
_binary_client: Optional[redis.Redis] = None
_text_pool: Optional[redis.ConnectionPool] = None
_text_client: Optional[redis.Redis] = None


def get_redis_client(decode_responses: bool = False) -> redis.Redis:
    """
    Returns a shared, lazily initialized Redis client backed by a ConnectionPool.
    Uses double-checked locking to avoid per-request connection churn and cold-start races.
    """
    global _binary_pool, _binary_client, _text_pool, _text_client

    if decode_responses:
        if _text_client is None:
            with _lock:
                if _text_client is None:
                    _text_pool = redis.ConnectionPool.from_url(
                        settings.REDIS_URL,
                        decode_responses=True,
                        socket_connect_timeout=1,
                    )
                    _text_client = redis.Redis(connection_pool=_text_pool)
        return _text_client

    if _binary_client is None:
        with _lock:
            if _binary_client is None:
                _binary_pool = redis.ConnectionPool.from_url(
                    settings.REDIS_URL,
                    decode_responses=False,
                    socket_connect_timeout=2,
                )
                _binary_client = redis.Redis(connection_pool=_binary_pool)
    return _binary_client

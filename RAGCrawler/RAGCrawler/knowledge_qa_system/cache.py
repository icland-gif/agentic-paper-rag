import os
import time
import json
import hashlib
import threading
from datetime import datetime, timedelta
from typing import Any, Optional, Callable
from functools import wraps

class CacheBackend:
    def get(self, key: str) -> Optional[Any]:
        raise NotImplementedError

    def set(self, key: str, value: Any, ttl: int = None) -> None:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    def exists(self, key: str) -> bool:
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError

class MemoryCache(CacheBackend):
    def __init__(self):
        self._cache = {}
        self._expiry = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            if key not in self._cache:
                return None

            if key in self._expiry and datetime.utcnow() > self._expiry[key]:
                del self._cache[key]
                del self._expiry[key]
                return None

            return self._cache[key]

    def set(self, key: str, value: Any, ttl: int = None) -> None:
        with self._lock:
            self._cache[key] = value

            if ttl:
                self._expiry[key] = datetime.utcnow() + timedelta(seconds=ttl)
            elif key in self._expiry:
                del self._expiry[key]

    def delete(self, key: str) -> None:
        with self._lock:
            self._cache.pop(key, None)
            self._expiry.pop(key, None)

    def exists(self, key: str) -> bool:
        with self._lock:
            if key not in self._cache:
                return False

            if key in self._expiry and datetime.utcnow() > self._expiry[key]:
                del self._cache[key]
                del self._expiry[key]
                return False

            return True

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._expiry.clear()

    def invalidate(self, pattern: str) -> int:
        with self._lock:
            import re
            try:
                regex = re.compile(pattern)
            except re.error:
                return 0
            keys_to_delete = [k for k in self._cache if regex.match(k)]
            for key in keys_to_delete:
                self._cache.pop(key, None)
                self._expiry.pop(key, None)
            return len(keys_to_delete)

    def size(self) -> int:
        with self._lock:
            return len(self._cache)

class RedisCache(CacheBackend):
    def __init__(self, redis_client=None):
        self._redis = redis_client
        self._memory_fallback = MemoryCache()
        self._use_redis = redis_client is not None

    def get(self, key: str) -> Optional[Any]:
        if not self._use_redis:
            return self._memory_fallback.get(key)

        try:
            value = self._redis.get(key)
            if value is None:
                return None
            return json.loads(value)
        except Exception:
            return self._memory_fallback.get(key)

    def set(self, key: str, value: Any, ttl: int = None) -> None:
        if not self._use_redis:
            self._memory_fallback.set(key, value, ttl)
            return

        try:
            serialized = json.dumps(value)
            if ttl:
                self._redis.setex(key, ttl, serialized)
            else:
                self._redis.set(key, serialized)
        except Exception:
            self._memory_fallback.set(key, value, ttl)

    def delete(self, key: str) -> None:
        if not self._use_redis:
            self._memory_fallback.delete(key)
            return

        try:
            self._redis.delete(key)
        except Exception:
            self._memory_fallback.delete(key)

    def exists(self, key: str) -> bool:
        if not self._use_redis:
            return self._memory_fallback.exists(key)

        try:
            return bool(self._redis.exists(key))
        except Exception:
            return self._memory_fallback.exists(key)

    def clear(self) -> None:
        if not self._use_redis:
            self._memory_fallback.clear()
            return

        try:
            self._redis.flushdb()
        except Exception:
            self._memory_fallback.clear()

    def invalidate(self, pattern: str) -> int:
        if not self._use_redis:
            return self._memory_fallback.invalidate(pattern)

        try:
            import re
            try:
                regex = re.compile(pattern)
            except re.error:
                return 0
            keys = list(self._redis.scan_iter(match=pattern))
            if not keys:
                return 0
            deleted = self._redis.delete(*keys)
            return deleted if deleted else len(keys)
        except Exception:
            return self._memory_fallback.invalidate(pattern)

class CacheManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        redis_client = None
        try:
            import redis
            redis_url = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
            redis_client = redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
            redis_client.ping()
        except Exception:
            redis_client = None  # Redis unavailable → fall back to in-memory cache

        self._cache = RedisCache(redis_client)
        self._enabled = redis_client is not None
        self._default_ttl = 300
        self._initialized = True

    def get(self, key: str, default: Any = None) -> Any:
        value = self._cache.get(key)
        return value if value is not None else default

    def set(self, key: str, value: Any, ttl: int = None) -> None:
        ttl = ttl if ttl is not None else self._default_ttl
        self._cache.set(key, value, ttl)

    def delete(self, key: str) -> None:
        self._cache.delete(key)

    def exists(self, key: str) -> bool:
        return self._cache.exists(key)

    def clear(self) -> None:
        self._cache.clear()

    def get_or_set(self, key: str, callable_fn: Callable[[], Any], ttl: int = None) -> Any:
        value = self.get(key)
        if value is not None:
            return value

        value = callable_fn()
        self.set(key, value, ttl)
        return value

    def invalidate(self, pattern: str) -> int:
        return self._cache.invalidate(pattern)

    @property
    def is_enabled(self) -> bool:
        return self._enabled

cache = CacheManager()

def cache_key(*args, **kwargs) -> str:
    key_parts = [str(arg) for arg in args]
    key_parts.extend([f'{k}={v}' for k, v in sorted(kwargs.items())])
    key_string = ':'.join(key_parts)
    return hashlib.md5(key_string.encode()).hexdigest()

def cached(key_prefix: str = '', ttl: int = 300, unless: Callable = None):
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            if unless and unless(*args, **kwargs):
                return func(*args, **kwargs)

            cache_key_value = f'{key_prefix}:{cache_key(*args, **kwargs)}'

            cached_value = cache.get(cache_key_value)
            if cached_value is not None:
                return cached_value

            result = func(*args, **kwargs)
            cache.set(cache_key_value, result, ttl)

            return result
        return wrapper
    return decorator

def invalidate_cache(key_pattern: str = None):
    if key_pattern:
        cache.delete(key_pattern)
    else:
        cache.clear()

import os
import json
import time
import threading
from typing import Any, Dict, Optional, Set
from datetime import datetime


class TaskStateBackend:
    def get(self, key: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def set(self, key: str, value: Dict[str, Any], ttl: int = None) -> None:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    def keys(self, pattern: str = "*") -> list:
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError


class MemoryTaskBackend(TaskStateBackend):
    def __init__(self):
        self._storage: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._storage.get(key)

    def set(self, key: str, value: Dict[str, Any], ttl: int = None) -> None:
        with self._lock:
            self._storage[key] = value

    def delete(self, key: str) -> None:
        with self._lock:
            self._storage.pop(key, None)

    def keys(self, pattern: str = "*") -> list:
        with self._lock:
            if pattern == "*":
                return list(self._storage.keys())
            import re
            regex = re.compile(pattern.replace("*", ".*").replace("?", "."))
            return [k for k in self._storage.keys() if regex.match(k)]

    def clear(self) -> None:
        with self._lock:
            self._storage.clear()


class RedisTaskBackend(TaskStateBackend):
    def __init__(self, redis_client=None):
        self._redis = redis_client
        self._memory_fallback = MemoryTaskBackend()
        self._use_redis = redis_client is not None
        self._prefix = "crawl_task:"

    def _make_key(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def _make_group_key(self, group_id: str) -> str:
        return f"crawl_group:{group_id}"

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if not self._use_redis:
            return self._memory_fallback.get(key)

        try:
            value = self._redis.get(self._make_key(key))
            if value is None:
                return None
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="ignore")
            return json.loads(value)
        except Exception:
            return self._memory_fallback.get(key)

    def set(self, key: str, value: Dict[str, Any], ttl: int = None) -> None:
        if not self._use_redis:
            self._memory_fallback.set(key, value, ttl)
            return

        try:
            serialized = json.dumps(value)
            if ttl:
                self._redis.setex(self._make_key(key), ttl, serialized)
            else:
                self._redis.set(self._make_key(key), serialized)
        except Exception:
            self._memory_fallback.set(key, value, ttl)

    def delete(self, key: str) -> None:
        if not self._use_redis:
            self._memory_fallback.delete(key)
            return

        try:
            self._redis.delete(self._make_key(key))
        except Exception:
            self._memory_fallback.delete(key)

    def keys(self, pattern: str = "*") -> list:
        if not self._use_redis:
            return self._memory_fallback.keys(pattern)

        try:
            full_pattern = f"{self._prefix}{pattern}"
            keys = list(self._redis.scan_iter(match=full_pattern))
            normalized = []
            for item in keys:
                value = item.decode("utf-8", errors="ignore") if isinstance(item, bytes) else str(item)
                normalized.append(value.replace(self._prefix, "", 1))
            return normalized
        except Exception:
            return self._memory_fallback.keys(pattern)

    def clear(self) -> None:
        if not self._use_redis:
            self._memory_fallback.clear()
            return

        try:
            keys = list(self._redis.scan_iter(match=f"{self._prefix}*"))
            if keys:
                self._redis.delete(*keys)
        except Exception:
            self._memory_fallback.clear()

    def get_group(self, group_id: str) -> Optional[Dict[str, Any]]:
        if not self._use_redis:
            with self._memory_fallback._lock:
                groups = self._memory_fallback._storage.get(f"group:{group_id}")
                return groups

        try:
            value = self._redis.get(self._make_group_key(group_id))
            if value is None:
                return None
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="ignore")
            return json.loads(value)
        except Exception:
            return None

    def set_group(self, group_id: str, value: Dict[str, Any], ttl: int = None) -> None:
        if not self._use_redis:
            with self._memory_fallback._lock:
                self._memory_fallback._storage[f"group:{group_id}"] = value
            return

        try:
            serialized = json.dumps(value)
            if ttl:
                self._redis.setex(self._make_group_key(group_id), ttl, serialized)
            else:
                self._redis.set(self._make_group_key(group_id), serialized)
        except Exception:
            with self._memory_fallback._lock:
                self._memory_fallback._storage[f"group:{group_id}"] = value

    def delete_group(self, group_id: str) -> None:
        if not self._use_redis:
            with self._memory_fallback._lock:
                self._memory_fallback._storage.pop(f"group:{group_id}", None)
            return

        try:
            self._redis.delete(self._make_group_key(group_id))
        except Exception:
            pass

    def group_keys(self) -> list:
        if not self._use_redis:
            with self._memory_fallback._lock:
                prefix = "group:"
                return [k.replace(prefix, "") for k in self._memory_fallback._storage.keys() if k.startswith(prefix)]

        try:
            keys = list(self._redis.scan_iter(match="crawl_group:*"))
            return [k.replace("crawl_group:", "") for k in keys]
        except Exception:
            return []


class TaskStateManager:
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
        enable_redis = str(os.getenv("RAGCRAWLER_ENABLE_REDIS", "")).strip().lower() in {"1", "true", "yes", "on"}
        if enable_redis:
            try:
                import redis
                redis_url = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
                redis_client = redis.from_url(redis_url)
                redis_client.ping()
            except Exception:
                redis_client = None

        if redis_client:
            self._backend = RedisTaskBackend(redis_client)
            self._use_redis = True
        else:
            self._backend = MemoryTaskBackend()
            self._use_redis = False

        self._initialized = True

    @property
    def is_redis_enabled(self) -> bool:
        return self._use_redis

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self._backend.get(task_id)

    def set_task(self, task_id: str, task_data: Dict[str, Any], ttl: int = None) -> None:
        self._backend.set(task_id, task_data, ttl)

    def delete_task(self, task_id: str) -> None:
        self._backend.delete(task_id)

    def get_all_tasks(self, pattern: str = "*") -> Dict[str, Dict[str, Any]]:
        result = {}
        for key in self._backend.keys(pattern):
            data = self._backend.get(key)
            if data:
                result[key] = data
        return result

    def clear_tasks(self) -> None:
        self._backend.clear()

    def get_group(self, group_id: str) -> Optional[Dict[str, Any]]:
        if isinstance(self._backend, RedisTaskBackend):
            return self._backend.get_group(group_id)
        elif isinstance(self._backend, MemoryTaskBackend):
            with self._backend._lock:
                return self._backend._storage.get(f"group:{group_id}")
        return None

    def set_group(self, group_id: str, group_data: Dict[str, Any], ttl: int = None) -> None:
        if isinstance(self._backend, RedisTaskBackend):
            self._backend.set_group(group_id, group_data, ttl)
        elif isinstance(self._backend, MemoryTaskBackend):
            with self._backend._lock:
                self._backend._storage[f"group:{group_id}"] = group_data

    def delete_group(self, group_id: str) -> None:
        if isinstance(self._backend, RedisTaskBackend):
            self._backend.delete_group(group_id)
        elif isinstance(self._backend, MemoryTaskBackend):
            with self._backend._lock:
                self._backend._storage.pop(f"group:{group_id}", None)

    def get_all_groups(self) -> Dict[str, Dict[str, Any]]:
        result = {}
        if isinstance(self._backend, RedisTaskBackend):
            for group_id in self._backend.group_keys():
                data = self._backend.get_group(group_id)
                if data:
                    result[group_id] = data
        elif isinstance(self._backend, MemoryTaskBackend):
            with self._backend._lock:
                prefix = "group:"
                for k, v in self._backend._storage.items():
                    if k.startswith(prefix):
                        group_id = k.replace(prefix, "")
                        result[group_id] = v
        return result


task_state = TaskStateManager()

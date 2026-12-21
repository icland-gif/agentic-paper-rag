import pytest
import time
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cache import (
    CacheBackend,
    MemoryCache,
    RedisCache,
    CacheManager,
    cache,
    cached,
    cache_key
)

class TestMemoryCache:
    def test_cache_set_and_get(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1')
        result = cache_backend.get('key1')

        assert result == 'value1'

    def test_cache_get_nonexistent(self):
        cache_backend = MemoryCache()

        result = cache_backend.get('nonexistent')

        assert result is None

    def test_cache_delete(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1')
        cache_backend.delete('key1')
        result = cache_backend.get('key1')

        assert result is None

    def test_cache_exists(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1')
        assert cache_backend.exists('key1') is True
        assert cache_backend.exists('nonexistent') is False

    def test_cache_clear(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1')
        cache_backend.set('key2', 'value2')
        cache_backend.clear()

        assert cache_backend.size() == 0

    def test_cache_ttl(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1', ttl=1)
        assert cache_backend.get('key1') == 'value1'

        time.sleep(1.1)

        assert cache_backend.get('key1') is None

    def test_cache_overwrite(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1')
        cache_backend.set('key1', 'value2')

        assert cache_backend.get('key1') == 'value2'

    def test_cache_size(self):
        cache_backend = MemoryCache()

        cache_backend.set('key1', 'value1')
        cache_backend.set('key2', 'value2')

        assert cache_backend.size() == 2

class TestCacheKey:
    def test_cache_key_basic(self):
        key1 = cache_key('arg1', 'arg2')
        key2 = cache_key('arg1', 'arg2')

        assert key1 == key2

    def test_cache_key_different_args(self):
        key1 = cache_key('arg1')
        key2 = cache_key('arg2')

        assert key1 != key2

    def test_cache_key_with_kwargs(self):
        key1 = cache_key('arg1', foo='bar')
        key2 = cache_key('arg1', foo='bar')

        assert key1 == key2

    def test_cache_key_order_matters(self):
        key1 = cache_key('arg1', 'arg2')
        key2 = cache_key('arg2', 'arg1')

        assert key1 != key2

class TestCachedDecorator:
    def test_cached_basic(self):
        call_count = 0

        @cached(key_prefix='test', ttl=60)
        def expensive_function():
            nonlocal call_count
            call_count += 1
            return 'result'

        result1 = expensive_function()
        result2 = expensive_function()

        assert result1 == 'result'
        assert result2 == 'result'
        assert call_count == 1

    def test_cached_with_args(self):
        call_count = 0

        @cached(key_prefix='test', ttl=60)
        def function_with_args(arg1, arg2):
            nonlocal call_count
            call_count += 1
            return f'{arg1}-{arg2}'

        result1 = function_with_args('a', 'b')
        result2 = function_with_args('a', 'b')
        result3 = function_with_args('a', 'c')

        assert result1 == 'a-b'
        assert result2 == 'a-b'
        assert result3 == 'a-c'
        assert call_count == 2

    def test_cached_unless(self):
        call_count = 0

        @cached(key_prefix='test', ttl=60, unless=lambda x: x == 'skip')
        def conditional_function(arg):
            nonlocal call_count
            call_count += 1
            return f'result-{arg}'

        result1 = conditional_function('skip')
        result2 = conditional_function('skip')
        result3 = conditional_function('normal')

        assert result1 == 'result-skip'
        assert result2 == 'result-skip'
        assert result3 == 'result-normal'
        assert call_count == 3

class TestCacheManager:
    def test_cache_manager_singleton(self):
        from cache import CacheManager

        manager1 = CacheManager()
        manager2 = CacheManager()

        assert manager1 is manager2

    def test_cache_get_set(self):
        test_cache = CacheManager()

        test_cache.set('test_key', 'test_value', ttl=60)
        result = test_cache.get('test_key')

        assert result == 'test_value'

    def test_cache_get_default(self):
        test_cache = CacheManager()

        result = test_cache.get('nonexistent', default='default_value')

        assert result == 'default_value'

    def test_cache_delete(self):
        test_cache = CacheManager()

        test_cache.set('test_key', 'test_value')
        test_cache.delete('test_key')

        assert test_cache.get('test_key') is None

    def test_cache_exists(self):
        test_cache = CacheManager()

        test_cache.set('test_key', 'test_value')

        assert test_cache.exists('test_key') is True
        assert test_cache.exists('nonexistent') is False

    def test_cache_get_or_set(self):
        test_cache = CacheManager()

        test_cache.set('test_key', 'cached_value')

        def expensive_operation():
            return 'new_value'

        result1 = test_cache.get_or_set('test_key', expensive_operation)
        result2 = test_cache.get_or_set('nonexistent_key', expensive_operation)

        assert result1 == 'cached_value'
        assert result2 == 'new_value'

class TestRedisCache:
    def test_redis_cache_fallback_to_memory(self):
        redis_cache = RedisCache(redis_client=None)

        redis_cache.set('key1', 'value1')
        result = redis_cache.get('key1')

        assert result == 'value1'

        redis_cache.delete('key1')
        assert redis_cache.get('key1') is None

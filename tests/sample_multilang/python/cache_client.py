"""
Python-side cache client.
In production this wraps the C++ CacheEngine via ctypes or pybind11.
Here it provides a pure-Python fallback that implements the same interface.
"""
from __future__ import annotations
import json
import time
from python.models import CacheEntry, CacheConfig, EvictionResult
from python.predictor import MLPredictor


class CacheEngine:
    """Python implementation of CacheEngine.

    Shares the same interface as smartcache::CacheEngine (C++) and
    com.smartcache.CacheEngine (Java) so clients can swap implementations.
    """

    def __init__(self, config: CacheConfig):
        self.config = config
        self._store: dict[str, CacheEntry] = {}
        self._hits = 0
        self._misses = 0
        self._predictor = MLPredictor(config)
        if config.eviction_strategy == "ml_predicted":
            self._predictor.load_model()

    def put(self, key: str, value: str, ttl_seconds: int = -1) -> bool:
        """Insert or update a cache entry."""
        if len(self._store) >= self.config.capacity:
            self.run_eviction()
        self._store[key] = CacheEntry(
            key=key,
            value=value,
            ttl_seconds=ttl_seconds if ttl_seconds >= 0 else self.config.ttl_seconds,
        )
        return True

    def get(self, key: str) -> CacheEntry | None:
        """Retrieve a cache entry; returns None if not found or expired."""
        entry = self._store.get(key)
        if entry is None:
            self._misses += 1
            return None
        if entry.is_expired():
            del self._store[key]
            self._misses += 1
            return None
        entry.access_count += 1
        self._hits += 1
        return entry

    def evict(self, key: str) -> bool:
        """Remove a specific key."""
        return self._store.pop(key, None) is not None

    def run_eviction(self) -> EvictionResult:
        """Run the configured eviction strategy."""
        strategy = self.config.eviction_strategy
        if strategy == "lru":
            return self._evict_lru()
        if strategy == "lfu":
            return self._evict_lfu()
        if strategy == "ml_predicted":
            return self._evict_ml_predicted()
        raise ValueError(f"Unknown eviction_strategy: {strategy}")

    def _evict_lru(self) -> EvictionResult:
        if not self._store:
            return EvictionResult(strategy_used="lru")
        key = min(self._store, key=lambda k: self._store[k].created_at)
        del self._store[key]
        return EvictionResult(evicted_keys=[key], freed_slots=1, strategy_used="lru")

    def _evict_lfu(self) -> EvictionResult:
        if not self._store:
            return EvictionResult(strategy_used="lfu")
        key = min(self._store, key=lambda k: self._store[k].access_count)
        del self._store[key]
        return EvictionResult(evicted_keys=[key], freed_slots=1, strategy_used="lfu")

    def _evict_ml_predicted(self) -> EvictionResult:
        if not self._store:
            return EvictionResult(strategy_used="ml_predicted")
        entries = list(self._store.values())
        self._predictor.score_all(entries)
        key = min(self._store, key=lambda k: self._store[k].priority)
        del self._store[key]
        return EvictionResult(evicted_keys=[key], freed_slots=1, strategy_used="ml_predicted")

    @property
    def size(self) -> int:
        return len(self._store)

    @property
    def capacity(self) -> int:
        return self.config.capacity

    @property
    def hit_rate(self) -> float:
        total = self._hits + self._misses
        return self._hits / total if total else 0.0

"""
Data models for SmartCache.
These dataclasses mirror the types defined in config/schema.json and the
C++ structs in cpp/cache_engine.h — all three representations share the same
field names so that JSON serialisation/deserialisation is schema-consistent.
"""
from __future__ import annotations
import time
from dataclasses import dataclass, field


@dataclass
class CacheEntry:
    """A single entry stored in the cache.

    Mirrors: schema.json#types.CacheEntry, smartcache::CacheEntry (C++),
             com.smartcache.CacheEntry (Java).
    """
    key: str
    value: str
    ttl_seconds: int = -1
    created_at: int = field(default_factory=lambda: int(time.time()))
    access_count: int = 0
    priority: float = 1.0

    def is_expired(self) -> bool:
        if self.ttl_seconds < 0:
            return False
        return (int(time.time()) - self.created_at) > self.ttl_seconds

    @classmethod
    def from_dict(cls, data: dict) -> CacheEntry:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    def to_dict(self) -> dict:
        return {
            "key":          self.key,
            "value":        self.value,
            "ttl_seconds":  self.ttl_seconds,
            "created_at":   self.created_at,
            "access_count": self.access_count,
            "priority":     self.priority,
        }


@dataclass
class CacheConfig:
    """Runtime configuration for a SmartCache instance.

    Mirrors: schema.json#types.CacheConfig, smartcache::CacheConfig (C++),
             com.smartcache.CacheConfig (Java).
    """
    capacity: int = 10_000
    eviction_strategy: str = "lru"
    ttl_seconds: int = 3_600
    enable_persistence: bool = False
    ml_model_path: str = ""

    @classmethod
    def from_json_file(cls, path: str) -> CacheConfig:
        import json
        with open(path) as f:
            data = json.load(f)
        return cls(
            capacity=data.get("capacity", cls.capacity),
            eviction_strategy=data.get("eviction_strategy", cls.eviction_strategy),
            ttl_seconds=data.get("ttl_seconds", cls.ttl_seconds),
            enable_persistence=data.get("enable_persistence", cls.enable_persistence),
            ml_model_path=data.get("ml_model_path", cls.ml_model_path),
        )


@dataclass
class EvictionResult:
    """Result of an eviction pass.

    Mirrors: schema.json#types.EvictionResult, smartcache::EvictionResult (C++),
             com.smartcache.EvictionResult (Java).
    """
    evicted_keys: list[str] = field(default_factory=list)
    freed_slots: int = 0
    strategy_used: str = ""

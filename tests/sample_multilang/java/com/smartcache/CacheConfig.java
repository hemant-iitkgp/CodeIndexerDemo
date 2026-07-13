package com.smartcache;

/**
 * Runtime configuration for a SmartCache instance.
 *
 * Mirrors: schema.json#types.CacheConfig, smartcache::CacheConfig (C++),
 *          python.models.CacheConfig (Python).
 *
 * All field names match the JSON config keys so Jackson deserialises
 * cache_config.json directly into this class without annotations.
 */
public class CacheConfig {

    public int     capacity          = 10_000;
    public String  eviction_strategy = "lru";
    public int     ttl_seconds       = 3_600;
    public boolean enable_persistence = false;
    public String  ml_model_path     = "";

    public CacheConfig() {}

    public CacheConfig(int capacity, String eviction_strategy) {
        this.capacity           = capacity;
        this.eviction_strategy  = eviction_strategy;
    }

    public boolean isValid() {
        return capacity > 0
            && eviction_strategy != null
            && !eviction_strategy.isEmpty();
    }
}

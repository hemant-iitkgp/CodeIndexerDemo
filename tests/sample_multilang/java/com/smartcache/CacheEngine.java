package com.smartcache;

/**
 * Interface for the SmartCache engine.
 *
 * Implemented by both the pure-Java engine and any JNI wrapper around
 * smartcache::CacheEngine (C++).  Same method signatures as the Python
 * CacheEngine in python/cache_client.py.
 */
public interface CacheEngine {

    /** Insert or update a cache entry. Returns false if capacity is exhausted. */
    boolean put(String key, String value, int ttl_seconds);

    /** Retrieve an entry by key. Returns null if missing or expired. */
    CacheEntry get(String key);

    /** Remove a specific key. Returns true if the key existed. */
    boolean evict(String key);

    /** Run the configured eviction strategy to free capacity. */
    EvictionResult run_eviction();

    int    size();
    int    capacity();
    double hit_rate();
}

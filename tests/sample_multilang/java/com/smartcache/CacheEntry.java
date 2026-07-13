package com.smartcache;

/**
 * A single entry stored in the cache.
 *
 * Mirrors: schema.json#types.CacheEntry, smartcache::CacheEntry (C++),
 *          python.models.CacheEntry (Python).
 *
 * Field names are kept identical to the JSON schema so that JSON
 * serialisation (Jackson/Gson) works without custom mapping.
 */
public class CacheEntry {

    public String key;
    public String value;
    public int    ttl_seconds;
    public long   created_at;
    public int    access_count;
    public double priority;

    public CacheEntry() {}

    public CacheEntry(String key, String value, int ttl_seconds) {
        this.key          = key;
        this.value        = value;
        this.ttl_seconds  = ttl_seconds;
        this.created_at   = System.currentTimeMillis() / 1000L;
        this.access_count = 0;
        this.priority     = 1.0;
    }

    /** Returns true if this entry has passed its TTL. */
    public boolean is_expired() {
        if (ttl_seconds < 0) return false;
        long now = System.currentTimeMillis() / 1000L;
        return (now - created_at) > ttl_seconds;
    }

    @Override
    public String toString() {
        return "CacheEntry{key=" + key + ", ttl=" + ttl_seconds
               + ", access_count=" + access_count + ", priority=" + priority + "}";
    }
}

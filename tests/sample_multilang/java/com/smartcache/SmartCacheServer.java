package com.smartcache;

import java.util.HashMap;
import java.util.Map;

/**
 * HTTP server that exposes the SmartCache engine as a REST API.
 *
 * Reads its configuration from cache_config.json via CacheConfig and
 * delegates storage to an in-process JavaCacheEngine.
 */
public class SmartCacheServer {

    private final CacheConfig    config;
    private final CacheEngine    engine;
    private       boolean        running;

    public SmartCacheServer(CacheConfig config, CacheEngine engine) {
        this.config = config;
        this.engine = engine;
        this.running = false;
    }

    /** Handle a GET /cache/{key} request. */
    public Map<String, Object> handleGet(String key) {
        CacheEntry entry = engine.get(key);
        Map<String, Object> response = new HashMap<>();
        if (entry == null) {
            response.put("status", "miss");
            response.put("key", key);
        } else {
            response.put("status", "hit");
            response.put("key",   entry.key);
            response.put("value", entry.value);
            response.put("priority", entry.priority);
        }
        return response;
    }

    /** Handle a PUT /cache/{key} request. */
    public Map<String, Object> handlePut(String key, String value, int ttl_seconds) {
        int ttl = ttl_seconds > 0 ? ttl_seconds : config.ttl_seconds;
        boolean ok = engine.put(key, value, ttl);
        Map<String, Object> response = new HashMap<>();
        response.put("status", ok ? "stored" : "full");
        response.put("key", key);
        response.put("engine_size", engine.size());
        return response;
    }

    /** Handle a DELETE /cache/{key} request. */
    public Map<String, Object> handleDelete(String key) {
        boolean removed = engine.evict(key);
        Map<String, Object> response = new HashMap<>();
        response.put("status", removed ? "evicted" : "not_found");
        response.put("key", key);
        return response;
    }

    /** Handle a POST /cache/evict request. */
    public Map<String, Object> handleForceEviction() {
        EvictionResult result = engine.run_eviction();
        Map<String, Object> response = new HashMap<>();
        response.put("evicted_keys",  result.evicted_keys);
        response.put("freed_slots",   result.freed_slots);
        response.put("strategy_used", result.strategy_used);
        response.put("hit_rate",      engine.hit_rate());
        return response;
    }

    public void start() { this.running = true; }
    public void stop()  { this.running = false; }
    public boolean isRunning() { return running; }
}

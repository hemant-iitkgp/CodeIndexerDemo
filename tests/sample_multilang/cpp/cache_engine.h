#pragma once
#include <string>
#include <unordered_map>
#include <vector>
#include <ctime>

namespace smartcache {

/** A single entry stored in the cache. Mirrors schema.json#types.CacheEntry */
struct CacheEntry {
    std::string key;
    std::string value;
    int         ttl_seconds;
    std::time_t created_at;
    int         access_count;
    double      priority;

    bool is_expired() const;
};

/** Runtime configuration. Mirrors schema.json#types.CacheConfig */
struct CacheConfig {
    int         capacity;
    std::string eviction_strategy;
    int         ttl_seconds;
    bool        enable_persistence;
    std::string ml_model_path;
};

/** Result of an eviction pass. Mirrors schema.json#types.EvictionResult */
struct EvictionResult {
    std::vector<std::string> evicted_keys;
    int                      freed_slots;
    std::string              strategy_used;
};

/** High-performance in-process cache engine */
class CacheEngine {
public:
    explicit CacheEngine(const CacheConfig& config);
    ~CacheEngine();

    /** Insert or update a cache entry */
    bool put(const std::string& key, const std::string& value, int ttl_seconds = -1);

    /** Retrieve a cache entry by key. Returns nullptr if not found or expired */
    const CacheEntry* get(const std::string& key);

    /** Remove a key from the cache */
    bool evict(const std::string& key);

    /** Run the configured eviction strategy to free capacity */
    EvictionResult run_eviction();

    int size() const;
    int capacity() const;
    double hit_rate() const;

private:
    CacheConfig config_;
    std::unordered_map<std::string, CacheEntry> store_;
    long long hits_;
    long long misses_;

    EvictionResult evict_lru();
    EvictionResult evict_lfu();
    EvictionResult evict_ml_predicted();
};

} // namespace smartcache

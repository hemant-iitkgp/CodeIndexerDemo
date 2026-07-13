#include "cache_engine.h"
#include <algorithm>
#include <stdexcept>
#include <ctime>

namespace smartcache {

bool CacheEntry::is_expired() const {
    if (ttl_seconds < 0) return false;
    return (std::time(nullptr) - created_at) > ttl_seconds;
}

CacheEngine::CacheEngine(const CacheConfig& config)
    : config_(config), hits_(0), misses_(0) {
    if (config_.capacity <= 0) {
        throw std::invalid_argument("capacity must be positive");
    }
    store_.reserve(config_.capacity);
}

CacheEngine::~CacheEngine() {}

bool CacheEngine::put(const std::string& key, const std::string& value, int ttl_seconds) {
    if ((int)store_.size() >= config_.capacity) {
        run_eviction();
    }
    CacheEntry entry;
    entry.key          = key;
    entry.value        = value;
    entry.ttl_seconds  = ttl_seconds < 0 ? config_.ttl_seconds : ttl_seconds;
    entry.created_at   = std::time(nullptr);
    entry.access_count = 0;
    entry.priority     = 1.0;
    store_[key] = entry;
    return true;
}

const CacheEntry* CacheEngine::get(const std::string& key) {
    auto it = store_.find(key);
    if (it == store_.end()) { misses_++; return nullptr; }
    if (it->second.is_expired()) {
        store_.erase(it);
        misses_++;
        return nullptr;
    }
    it->second.access_count++;
    hits_++;
    return &it->second;
}

bool CacheEngine::evict(const std::string& key) {
    return store_.erase(key) > 0;
}

EvictionResult CacheEngine::run_eviction() {
    if (config_.eviction_strategy == "lru")          return evict_lru();
    if (config_.eviction_strategy == "lfu")          return evict_lfu();
    if (config_.eviction_strategy == "ml_predicted") return evict_ml_predicted();
    throw std::runtime_error("Unknown eviction_strategy: " + config_.eviction_strategy);
}

EvictionResult CacheEngine::evict_lru() {
    // Evict the least-recently-used entry (approximated by lowest access_count)
    EvictionResult result;
    result.strategy_used = "lru";
    if (store_.empty()) return result;
    auto oldest = std::min_element(store_.begin(), store_.end(),
        [](const auto& a, const auto& b) {
            return a.second.access_count < b.second.access_count;
        });
    result.evicted_keys.push_back(oldest->first);
    store_.erase(oldest);
    result.freed_slots = 1;
    return result;
}

EvictionResult CacheEngine::evict_lfu() {
    EvictionResult result;
    result.strategy_used = "lfu";
    if (store_.empty()) return result;
    auto least = std::min_element(store_.begin(), store_.end(),
        [](const auto& a, const auto& b) {
            return a.second.access_count < b.second.access_count;
        });
    result.evicted_keys.push_back(least->first);
    store_.erase(least);
    result.freed_slots = 1;
    return result;
}

EvictionResult CacheEngine::evict_ml_predicted() {
    // Evict entry with lowest ML-assigned priority score
    EvictionResult result;
    result.strategy_used = "ml_predicted";
    if (store_.empty()) return result;
    auto lowest = std::min_element(store_.begin(), store_.end(),
        [](const auto& a, const auto& b) {
            return a.second.priority < b.second.priority;
        });
    result.evicted_keys.push_back(lowest->first);
    store_.erase(lowest);
    result.freed_slots = 1;
    return result;
}

int CacheEngine::size()     const { return (int)store_.size(); }
int CacheEngine::capacity() const { return config_.capacity; }
double CacheEngine::hit_rate() const {
    long long total = hits_ + misses_;
    return total == 0 ? 0.0 : (double)hits_ / total;
}

} // namespace smartcache

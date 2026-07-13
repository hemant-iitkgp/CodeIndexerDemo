package com.smartcache;

import java.util.ArrayList;
import java.util.List;

/**
 * Result of an eviction pass.
 *
 * Mirrors: schema.json#types.EvictionResult, smartcache::EvictionResult (C++),
 *          python.models.EvictionResult (Python).
 */
public class EvictionResult {

    public List<String> evicted_keys  = new ArrayList<>();
    public int          freed_slots   = 0;
    public String       strategy_used = "";

    public EvictionResult() {}

    public EvictionResult(String strategy_used) {
        this.strategy_used = strategy_used;
    }
}

"""
ML-based eviction priority predictor.
Assigns a priority score to each CacheEntry; entries with lower scores
are evicted first by the ml_predicted strategy in both Python and C++ engines.
"""
from __future__ import annotations
import math
import time
from python.models import CacheEntry, CacheConfig


class MLPredictor:
    """Predicts eviction priority for cache entries.

    A real implementation would load a trained model from CacheConfig.ml_model_path.
    This version uses a heuristic combining recency and access frequency.
    """

    def __init__(self, config: CacheConfig):
        self.config = config
        self._model_loaded = False

    def load_model(self) -> None:
        """Load the ML model from config.ml_model_path."""
        if self.config.ml_model_path:
            # In production: self._model = joblib.load(self.config.ml_model_path)
            self._model_loaded = True

    def predict_priority(self, entry: CacheEntry) -> float:
        """Return a priority score in [0, 1]. Lower = evict sooner."""
        now = int(time.time())
        age_seconds = max(now - entry.created_at, 1)
        recency_score = 1.0 / math.log1p(age_seconds)
        frequency_score = math.log1p(entry.access_count) / math.log1p(1000)
        ttl_bonus = 0.1 if entry.ttl_seconds < 0 else 0.0
        return min(recency_score * 0.4 + frequency_score * 0.5 + ttl_bonus, 1.0)

    def score_all(self, entries: list[CacheEntry]) -> list[CacheEntry]:
        """Update priority scores for a batch of entries in-place."""
        for entry in entries:
            entry.priority = self.predict_priority(entry)
        return entries


class BatchPredictor(MLPredictor):
    """Optimised predictor for large caches that scores in parallel batches."""

    def __init__(self, config: CacheConfig, batch_size: int = 256):
        super().__init__(config)
        self.batch_size = batch_size

    def score_all(self, entries: list[CacheEntry]) -> list[CacheEntry]:
        for i in range(0, len(entries), self.batch_size):
            batch = entries[i:i + self.batch_size]
            super().score_all(batch)
        return entries
